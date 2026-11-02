"""Content-free Google error categories; never persist provider URLs or messages."""
import json
from dataclasses import dataclass
from google.auth.exceptions import RefreshError
from googleapiclient.errors import HttpError


@dataclass(frozen=True)
class GoogleFailure:
    category: str
    http_status: int | None = None
    permanent: bool = False


def google_failure(error):
    if isinstance(error,RefreshError):return GoogleFailure('authorization_required',permanent=True)
    if not isinstance(error,HttpError):return None
    status=getattr(error.resp,'status',None)
    reasons=set()
    try:
        if len(error.content)<=16384:
            body=json.loads(error.content).get('error',{})
            reasons={row.get('reason') for row in body.get('errors',[]) if isinstance(row,dict)}
    except (ValueError,TypeError,AttributeError):pass
    if status==429 or reasons & {'rateLimitExceeded','userRateLimitExceeded','dailyLimitExceeded','quotaExceeded'}:
        return GoogleFailure('quota_limited',status)
    if status==401 or reasons & {'authError','insufficientPermissions','insufficientAuthenticationScopes'}:
        return GoogleFailure('authorization_required',status,True)
    if status==403:return GoogleFailure('permission_denied',status,True)
    if status==404:return GoogleFailure('resource_not_found',status,True)
    if status in {400,405,422}:return GoogleFailure('invalid_request',status,True)
    if isinstance(status,int) and status>=500:return GoogleFailure('provider_unavailable',status)
    return GoogleFailure('provider_http_error',status)
