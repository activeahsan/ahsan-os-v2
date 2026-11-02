from datetime import date
import json
import httpx
import pytest
from sqlalchemy import select,func
from ahsan_os.models import Profile,ProjectionOutbox
from ahsan_os.services.prayers import (PrayerPreferences,ApproximateLocation,preferences,
    preferences_payload,save_preferences,lookup_timings,preview_timings,fetch_timings)


def response_for(request,on,zone='Asia/Karachi'):
    return httpx.Response(200,json={'data':{'meta':{'timezone':zone},
        'date':{'gregorian':{'date':on.strftime('%d-%m-%Y')}},
        'timings':{'Fajr':'05:10','Dhuhr':'12:20','Asr':'15:30','Maghrib':'18:00','Isha':'19:10'}}})


def test_location_is_coarsened_and_invalid_coordinates_fail():
    p=ApproximateLocation(latitude=24.864561,longitude=67.065432)
    assert p.model_dump()=={'latitude':24.86,'longitude':67.07}
    for point in [{'latitude':91,'longitude':0},{'latitude':0,'longitude':181},
                  {'latitude':float('nan'),'longitude':0},{'latitude':True,'longitude':0},
                  {'latitude':'24.86','longitude':0},{'latitude':1,'longitude':2,'accuracy':3}]:
        with pytest.raises(ValueError):ApproximateLocation.model_validate(point)


def test_location_does_not_infer_method_school_or_enable_reminders(session,settings):
    initial=preferences_payload(preferences(session,settings))
    assert 'location' not in initial  # Legacy clients retain their response shape.
    for values in [{'location':{'latitude':24.86,'longitude':67.07},'reminders':['fajr']},
                   {'method':1,'school':1,'reminders':['fajr']}]:
        with pytest.raises(ValueError):save_preferences(session,settings,values,1)
    saved=save_preferences(session,settings,{'location':{'latitude':24.86456,'longitude':67.06543},'method':1,'school':1},1)
    assert saved['reminders']==[]
    assert saved['location']=={'latitude':24.86,'longitude':67.07}
    assert '24.86456' not in json.dumps(session.get(Profile,settings.user_id).profile_data)
    with pytest.raises(ValueError):save_preferences(session,settings,saved,1)


def test_unsaved_preview_uses_only_coarse_location_and_never_enqueues(session,settings,monkeypatch):
    from ahsan_os.services import prayers
    from ahsan_os.models import utc_now
    on=utc_now().astimezone(__import__('zoneinfo').ZoneInfo('Asia/Karachi')).date()
    raw={'location':{'latitude':24.864561,'longitude':67.065432},'method':1,'school':1,'reminders':['fajr']}
    seen=[]
    def answer(request):seen.append(request);return response_for(request,on)
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        result=preview_timings(raw,client=client)
    assert result['saved'] is False and result['status']=='received'
    assert len(result['timings'])==5 and len(seen)==1
    assert seen[0].url.path.endswith('/timings/'+on.strftime('%d-%m-%Y'))
    assert dict(seen[0].url.params)=={'method':'1','school':'1','timezonestring':'Asia/Karachi','latitude':'24.86','longitude':'67.07'}
    assert preferences(session,settings).reminders==[]
    assert preferences(session,settings).location is None
    assert session.scalar(select(func.count()).select_from(ProjectionOutbox))==0


def test_city_lookup_remains_available_and_wrong_zone_or_date_is_rejected():
    p=PrayerPreferences(city='Synthetic city',country='Pakistan',method=1,school=0)
    on=date(2026,10,16);seen=[]
    def answer(request):seen.append(request);return response_for(request,on)
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        assert lookup_timings(p,on,client=client)['status']=='received'
    assert '/timingsByCity/' in seen[0].url.path
    assert 'latitude' not in seen[0].url.params
    for mismatch in [lambda r:response_for(r,on,zone='UTC'),lambda r:response_for(r,date(2026,10,15))]:
        with httpx.Client(transport=httpx.MockTransport(mismatch)) as client:
            assert lookup_timings(p,on,client=client)['status']=='unavailable'


def test_coordinate_cache_is_partitioned_and_preview_keeps_reminders_off(session,settings):
    on=date(2026,10,16);calls=[]
    raw={'location':{'latitude':24.86,'longitude':67.07},'method':1,'school':1,'reminders':['dhuhr']}
    save_preferences(session,settings,raw,1)
    def answer(request):calls.append(request);return response_for(request,on)
    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        assert fetch_timings(session,settings,on,client=client)['status']=='received'
        assert fetch_timings(session,settings,on,client=client)['status']=='cached'
        save_preferences(session,settings,{**raw,'location':{'latitude':25.0,'longitude':67.0}},2)
        assert fetch_timings(session,settings,on,client=client)['status']=='received'
        save_preferences(session,settings,{**raw,'reminders':[]},3)
        assert fetch_timings(session,settings,on,client=client)['status']=='disabled'
    assert len(calls)==2


def test_changed_preferences_cancel_only_prayer_jobs_and_delivery_rechecks(session,settings):
    from ahsan_os.services.checkins import _enqueue
    from ahsan_os.services.notification_preflight import refresh
    from ahsan_os.models import utc_now
    raw={'city':'Synthetic city','country':'Pakistan','method':1,'school':1,'reminders':['dhuhr']}
    save_preferences(session,settings,raw,1)
    _enqueue(session,settings,'prayer-test','Synthetic reminder',prayer='dhuhr',prayer_preferences_version=2)
    _enqueue(session,settings,'routine-test','Synthetic check-in',checkin_kind='morning')
    jobs=list(session.scalars(select(ProjectionOutbox)))
    prayer=next(j for j in jobs if j.payload.get('prayer'))
    routine=next(j for j in jobs if not j.payload.get('prayer'))
    save_preferences(session,settings,{**raw,'reminders':[]},2)
    assert prayer.status=='cancelled' and routine.status=='pending'
    assert refresh(session,settings,prayer,utc_now())=='prayer_reminder_disabled'
    save_preferences(session,settings,raw,3)
    assert refresh(session,settings,prayer,utc_now())=='prayer_preferences_changed'


def test_preview_endpoint_auth_and_explicit_shape(settings,monkeypatch):
    from fastapi import HTTPException
    from ahsan_os.api import prayers_timings_preview
    from ahsan_os.services import prayers
    called=[]
    monkeypatch.setattr(prayers,'preview_timings',lambda raw:called.append(raw) or {'saved':False})
    with pytest.raises(HTTPException) as rejected:
        prayers_timings_preview({'preferences':{}},authorization=None,settings=settings)
    assert rejected.value.status_code==401 and not called
    with pytest.raises(HTTPException):
        prayers_timings_preview({'preferences':{},'confirmed':True},authorization='Bearer core-secret',settings=settings)
    assert not called
    assert prayers_timings_preview({'preferences':{}},authorization='Bearer core-secret',settings=settings)=={'saved':False}


def test_location_change_does_not_repeat_delivered_prayer_and_travel_pauses(session,settings,monkeypatch):
    from datetime import datetime,time,timezone
    from zoneinfo import ZoneInfo
    from ahsan_os.models import utc_now
    from ahsan_os.services import prayers
    on=utc_now().astimezone(ZoneInfo('Asia/Karachi')).date()
    now=datetime.combine(on,time(12,25),ZoneInfo('Asia/Karachi')).astimezone(timezone.utc)
    due=datetime.combine(on,time(12,20),ZoneInfo('Asia/Karachi')).astimezone(timezone.utc)
    monkeypatch.setattr(prayers,'fetch_timings',lambda *a,**k:{'timings':{'dhuhr':due.isoformat()}})
    raw={'location':{'latitude':24.86,'longitude':67.07},'method':1,'school':1,'reminders':['dhuhr']}
    save_preferences(session,settings,raw,1)
    assert prayers.schedule(session,settings,now)==1
    job=session.scalar(select(ProjectionOutbox));job.status='completed';session.flush()
    save_preferences(session,settings,{**raw,'location':{'latitude':25.0,'longitude':67.0}},2)
    assert prayers.schedule(session,settings,now)==0
    profile=session.get(Profile,settings.user_id);profile.travel_timezone='Europe/London';profile.travel_until=on
    assert prayers.schedule(session,settings,now)==0
