"""Owner-only Discord DM receiver. No historical fetch, model calls or scheduler."""
import asyncio
import logging
import os
from pathlib import Path
import json
import discord
from discord.ext import tasks
from .settings import get_settings
from .database import SessionLocal
from .services.discord_intake import enqueue
from .services.connections import record_connection


def main():
    settings=get_settings()
    if settings.notification_channel!='discord' or not settings.discord_dm_channel_id:
        raise ValueError('Reviewed Discord private destination required')
    intents=discord.Intents.none();intents.dm_messages=True
    if settings.discord_guild_id:
        intents.guilds=True;intents.guild_messages=True;intents.message_content=True
    client=discord.Client(intents=intents,max_messages=None)
    status_path=Path(os.environ['AHSAN_DESKTOP_STATE'])/'discord-gateway-status.json'

    def status(state):
        from .models import utc_now
        status_path.write_text(json.dumps({'state':state,'at':utc_now().isoformat(),
            'application_id':settings.discord_application_id,'channel_id':settings.discord_dm_channel_id,
            'guild_id':settings.discord_guild_id}),encoding='utf-8')

    @tasks.loop(seconds=60)
    async def heartbeat():
        if client.is_ready():status('connected')

    def persist(item,interaction=False):
        with SessionLocal() as session:return enqueue(session,settings,item,interaction=interaction)

    @client.event
    async def on_ready():
        if str(client.user.id)!=settings.discord_application_id:
            status('identity_mismatch');await client.close();return
        from .services.discord_channel import verify_destination
        try:await verify_destination(settings)
        except Exception:
            status('destination_verification_failed');await client.close();return
        status('connected')
        if not heartbeat.is_running():heartbeat.start()
        with SessionLocal() as session:
            record_connection(session,'discord',status='connected',success=True,
                              details={'gateway_connected':True,'owner_only_destination':True,
                                       'private_server_channel':bool(settings.discord_guild_id)})
            session.commit()

    @client.event
    async def on_disconnect():status('reconnecting')

    @client.event
    async def on_resumed():status('connected')

    @client.event
    async def on_message(message):
        if (str(message.guild.id) if message.guild else '')!=settings.discord_guild_id or message.author.bot or str(message.author.id)!=settings.discord_owner_id or str(message.channel.id)!=settings.discord_dm_channel_id:return
        item={'id':str(message.id),'channel_id':str(message.channel.id),'author':{'id':str(message.author.id),'bot':False},
              'timestamp':message.created_at.isoformat(),'content':message.content,'guild_id':settings.discord_guild_id,
              'attachments':[{'id':str(a.id),'size':a.size,'content_type':a.content_type} for a in message.attachments]}
        if message.reference and message.reference.message_id:
            item['message_reference']={'message_id':str(message.reference.message_id),'channel_id':str(message.channel.id)}
        await asyncio.to_thread(persist,item)

    @client.event
    async def on_interaction(interaction):
        if (str(interaction.guild_id) if interaction.guild_id else '')!=settings.discord_guild_id or str(interaction.user.id)!=settings.discord_owner_id or str(interaction.channel_id)!=settings.discord_dm_channel_id:return
        if interaction.type!=discord.InteractionType.component:return
        item={'id':str(interaction.id),'type':3,'user':{'id':str(interaction.user.id)},
              'channel_id':str(interaction.channel_id),'data':interaction.data,'guild_id':settings.discord_guild_id,
              'message':{'id':str(interaction.message.id),'channel_id':str(interaction.channel_id)}}
        try:
            await asyncio.to_thread(persist,item,True)
            await interaction.response.defer() # Transport ACK only; Core resolves control.
        except ValueError:
            await interaction.response.send_message('This control is unavailable. Open ChatGPT to check its current state.')

    @client.event
    async def on_error(event,*args,**kwargs):
        # SDK's default handler logs message objects/tracebacks. Never do so.
        status('handler_error')

    logging.getLogger('discord').setLevel(logging.CRITICAL)
    status('starting')
    client.run(settings.discord_bot_token,log_handler=None)


if __name__=='__main__':
    try:main()
    except Exception:raise SystemExit(1) from None
