"""Owner-only Discord delivery to an explicitly pinned private destination.

discord_dm_channel_id retains its initial config name for compatibility. A guild
destination additionally requires discord_guild_id and permission verification;
there is never an automatic DM-to-server fallback.
"""
import asyncio
from urllib.parse import urlparse
import httpx


class DiscordRateLimited(RuntimeError):
    def __init__(self,seconds):
        super().__init__('Discord rate limited');self.retry_after=min(3600,max(1,float(seconds)))


def configured(settings):
    return (settings.notification_channel=='discord' and settings.discord_bot_token
            and settings.discord_owner_id.isdigit() and settings.discord_dm_channel_id.isdigit())


async def api(settings,method,path,payload=None):
    if not settings.discord_bot_token:raise ValueError('Discord credential unavailable')
    if not path.startswith('/') or '://' in path:raise ValueError('Discord relative API path required')
    async with httpx.AsyncClient(base_url='https://discord.com/api/v10',timeout=20,
            headers={'Authorization':'Bot '+settings.discord_bot_token},follow_redirects=False) as client:
        response=await client.request(method,path,json=payload)
    if response.status_code==429:
        raise DiscordRateLimited(response.json().get('retry_after',60))
    response.raise_for_status()
    return response.json() if response.content else {}


def validate_destination(settings,channel,guild=None,roles=None):
    if channel.get('id')!=settings.discord_dm_channel_id:
        raise ValueError('Discord destination changed')
    if not settings.discord_guild_id:
        if channel.get('type')!=1 or len(channel.get('recipients',[]))!=1 or channel['recipients'][0].get('id')!=settings.discord_owner_id:
            raise ValueError('Private DM owner mismatch')
        return
    if channel.get('type')!=0 or channel.get('guild_id')!=settings.discord_guild_id:
        raise ValueError('Approved private channel required')
    if not guild or guild.get('id')!=settings.discord_guild_id or guild.get('owner_id')!=settings.discord_owner_id:
        raise ValueError('Server must belong to the verified owner')
    overwrites=channel.get('permission_overwrites',[])
    everyone=[p for p in overwrites if p.get('id')==settings.discord_guild_id and p.get('type')==0]
    if len(everyone)!=1 or not int(everyone[0].get('deny',0))&1024 or int(everyone[0].get('allow',0))&1024:
        raise ValueError('Public role must be denied channel visibility')
    for rule in overwrites:
        if int(rule.get('allow',0))&1024 and (rule.get('type')!=1 or rule.get('id') not in {settings.discord_owner_id,settings.discord_application_id}):
            raise ValueError('An unapproved identity can view the channel')
    bot=[p for p in overwrites if p.get('type')==1 and p.get('id')==settings.discord_application_id]
    if len(bot)!=1 or not int(bot[0].get('allow',0))&1024 or int(bot[0].get('deny',0))&3072:
        raise ValueError('Explicit bot visibility and send access required')
    if roles is None or any(int(role.get('permissions',0))&8 for role in roles):
        raise ValueError('Unexpected Administrator role; private destination requires review')
    # Discord's private-channel creator grants member visibility; Send Messages
    # can legitimately be inherited from @everyone / the bot's managed role.
    bot_roles=[r for r in roles if r.get('id')==settings.discord_guild_id or (r.get('tags') or {}).get('bot_id')==settings.discord_application_id]
    inherited_send=any(int(r.get('permissions',0))&2048 for r in bot_roles)
    role_denied_send=any(p.get('type')==0 and p.get('id') in {r['id'] for r in bot_roles} and int(p.get('deny',0))&2048 for p in overwrites)
    if not int(bot[0].get('allow',0))&2048 and (not inherited_send or role_denied_send):
        raise ValueError('Bot cannot send to the approved private channel')


async def verify_destination(settings):
    channel=await api(settings,'GET','/channels/'+settings.discord_dm_channel_id)
    guild=roles=None
    if settings.discord_guild_id:
        guild=await api(settings,'GET','/guilds/'+settings.discord_guild_id)
        roles=await api(settings,'GET','/guilds/'+settings.discord_guild_id+'/roles')
    validate_destination(settings,channel,guild,roles)
    return True


def chunks(text,limit=1900):
    while text:
        units=end=0
        for index,char in enumerate(text):
            size=2 if ord(char)>0xffff else 1
            if units+size>limit:break
            units+=size;end=index+1
        if not end:raise ValueError('Message limit too small')
        if end<len(text):
            boundary=text.rfind('\n\n',0,end)
            if boundary>400:end=boundary
        yield text[:end]
        text=text[end:]


def components(markup):
    rows=[]
    for row in (markup or {}).get('inline_keyboard',[]):
        buttons=[]
        for button in row:
            if 'url' in button:
                if urlparse(button['url']).scheme!='https':raise ValueError('HTTPS button required')
                buttons.append({'type':2,'style':5,'label':button['text'][:80],'url':button['url']})
            else:
                identity=button['callback_data']
                if len(identity)>100:raise ValueError('Button identity too long')
                buttons.append({'type':2,'style':2,'label':button['text'][:80],'custom_id':identity})
        if len(buttons)>5:raise ValueError('Too many buttons in a row')
        if buttons:rows.append({'type':1,'components':buttons})
    if len(rows)>5:raise ValueError('Too many button rows')
    return rows


async def send_message(settings,chat_id,text,reply_markup=None,*,routine=False):
    from .telegram import TelegramDeliveryUnknown
    if not configured(settings) or str(chat_id)!=str(settings.telegram_allowed_user_id):
        raise ValueError('Discord private owner destination unavailable')
    # One routine envelope consumes one daily-cap reservation. Never split it
    # into multiple physical notifications. Embeds preserve longer exact text.
    if routine and len(text.encode('utf-16-le'))//2>4096:
        raise ValueError('Routine Discord message exceeds single-message limit')
    await verify_destination(settings)
    parts=[text] if routine else list(chunks(text));receipts=[]
    for index,part in enumerate(parts):
        payload={'content':part,'allowed_mentions':{'parse':[]},'flags':4}
        # Only proactive routine prompts ping the pinned owner. Arbitrary source
        # prose cannot mention other users/roles/everyone; replies stay quiet.
        if routine and settings.discord_guild_id:
            payload['content']=f'<@{settings.discord_owner_id}>\n'+part
            payload['allowed_mentions']={'parse':[], 'users':[settings.discord_owner_id], 'replied_user':False}
        if routine and len(payload['content'].encode('utf-16-le'))//2>1900:
            payload['content']=f'<@{settings.discord_owner_id}>' if settings.discord_guild_id else ''
            payload['embeds']=[{'description':part}]
            payload['flags']=0
        if index==len(parts)-1 and reply_markup:payload['components']=components(reply_markup)
        try:
            response=await api(settings,'POST','/channels/'+settings.discord_dm_channel_id+'/messages',payload)
        except httpx.TransportError:
            raise TelegramDeliveryUnknown(receipts) from None
        except Exception:
            if receipts:raise TelegramDeliveryUnknown(receipts) from None
            raise
        identity=response.get('id')
        if not isinstance(identity,str) or not identity.isdigit():raise TelegramDeliveryUnknown(receipts)
        receipts.append(int(identity))
    return receipts


async def download_voice(settings,reference):
    # Fetch the attachment from its authenticated message, not an arbitrary URL.
    parts=reference.split(':')
    if len(parts)!=4 or parts[0]!='discord' or not all(p.isdigit() for p in parts[1:]):
        raise ValueError('Invalid Discord attachment reference')
    _,channel,message,attachment=parts
    if channel!=settings.discord_dm_channel_id:raise ValueError('Attachment channel mismatch')
    item=await api(settings,'GET',f'/channels/{channel}/messages/{message}')
    if (item.get('author') or {}).get('id')!=settings.discord_owner_id:
        raise ValueError('Attachment owner mismatch')
    matches=[a for a in item.get('attachments',[]) if a.get('id')==attachment]
    if len(matches)!=1 or not (matches[0].get('content_type') or '').startswith('audio/'):
        raise ValueError('Audio attachment required')
    audio=matches[0];url=urlparse(audio.get('url',''))
    if url.scheme!='https' or url.hostname not in {'cdn.discordapp.com','media.discordapp.net'} or audio.get('size',20_000_001)>20_000_000:
        raise ValueError('Unsafe or oversized audio attachment')
    result=bytearray()
    async with httpx.AsyncClient(timeout=30,follow_redirects=False) as client:
        async with client.stream('GET',audio['url']) as response:
            response.raise_for_status()
            async for block in response.aiter_bytes():
                result.extend(block)
                if len(result)>20_000_000:raise ValueError('Audio exceeds limit')
    return bytes(result)
