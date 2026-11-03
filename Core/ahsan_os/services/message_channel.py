"""Request-scoped source attribution while reusing the established inbox workflow.

Legacy Python/queue names remain compatible; canonical evidence names the actual
channel. Identity translation occurs only after Discord's owner/DM checks.
"""
from contextvars import ContextVar
from contextlib import contextmanager

_channel=ContextVar('message_channel',default='telegram')


def channel():return _channel.get()


def source_name(name):
    if channel()=='discord' and name.startswith('telegram'):
        return 'discord'+name[len('telegram'):]
    return name


def message_identity(settings,identity):
    return f'{settings.user_id}:'+('discord:' if channel()=='discord' else '')+f'update:{identity}'


@contextmanager
def using_channel(name):
    if name not in {'telegram','discord'}:raise ValueError('Unsupported message channel')
    token=_channel.set(name)
    try:yield
    finally:_channel.reset(token)
