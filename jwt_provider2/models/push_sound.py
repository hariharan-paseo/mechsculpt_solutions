# -*- coding: utf-8 -*-
"""
Notification sound of the push messages (new in 20.0.1.16.0).

The MechSculpt app has its own sounds built in. The phone only plays them when the FCM message names
them (app developer's document "Odoo push notifications: custom sound", 19 Dec 2026). Every push that has a
notification part (title and body) must carry three fields:

    android.notification.channel_id   Android 8+: the channel decides the sound
    android.notification.sound        Android 7 and earlier, no file extension
    apns.payload.aps.sound            iPhone, with the .caf extension

The values are case sensitive and must match the files in the app. Pushes of this module always have
a notification part, so every one of them gets the fields (see _push_message in mobile_notification.py).
Data-only pushes would need none, but this module does not send any.

Which sound? TYPE_SOUND below says which sound each notification type plays. On Android 8+ the channel
decides the sound, so every sound has its own channel (the app must create them, one per sound):

    chime    general_v2    everything not listed in TYPE_SOUND
    alert    alert_v2      action needed
    success  success_v2    approved / done
    pop      pop_v2        low priority

The names are the defaults of CHANNELS and can be changed in the system parameters
mech.push_channel_<sound> without a new module version, so they MUST be the ids the app team creates.
A phone whose app does not have the channel yet plays the app's default channel (nothing breaks).
iPhone needs no channel, it plays the .caf file. Setting mech.push_sound_per_type to False sends the chime
on general_v2 for every push again.

System parameters (Settings > Technical > System Parameters):
    mech.push_channel_id       channel of the chime, general_v2 (the old channel "general" is retired, never send it)
    mech.push_sound_per_type   True (default) = TYPE_SOUND and one channel per sound, False = chime for all
    mech.push_channel_alert / _success / _pop    Android channel of that sound (defaults above)
"""

DEFAULT_CHANNEL = 'general_v2'
DEFAULT_SOUND = 'chime'

# sound -> Android channel id (chime = mech.push_channel_id). Confirm these ids with the app team.
CHANNELS = {'alert': 'alert_v2', 'success': 'success_v2', 'pop': 'pop_v2'}

# sound -> (Android sound, iPhone sound). Names of the files built into the app.
SOUNDS = {
    'chime': ('mech_chime', 'mech_chime.caf'),        # calm two-note rising bell, 1.1 s, default for all
    'pop': ('mech_pop', 'mech_pop.caf'),              # short soft pluck, 0.4 s, low priority
    'alert': ('mech_alert', 'mech_alert.caf'),        # three quick rising pings, 1.0 s, action needed
    'success': ('mech_success', 'mech_success.caf'),  # warm rising arpeggio, 1.1 s, approved / done
}

# Proposed split for the open question "which push types are action needed, success, low priority?".
# Used when mech.push_sound_per_type is True (default). Anything not listed plays the chime.
TYPE_SOUND = {
    'rfq_rejected': 'alert',             # action needed: fix and resubmit
    'checkin_reminder': 'alert',         # action needed: check in now
    'checkout_reminder': 'alert',        # action needed: check out
    'rfq_approved': 'success',
    'rfq_extension_approved': 'success',
    'overtime_approved': 'success',
    'leave_approved': 'success',
    'rfq_lost': 'pop',                   # information only
    'rfq_extension_refused': 'pop',
    'overtime_rejected': 'pop',
    'leave_rejected': 'pop',
    # 'other' (also the test push): chime
}


def sound_settings(params):
    """Read the settings once per batch. ``params`` is ir.config_parameter (sudo)."""
    return {
        'channel': (params.get_str('mech.push_channel_id') or '').strip() or DEFAULT_CHANNEL,
        'per_type': params.get_bool('mech.push_sound_per_type', True),
        'channels': {name: (params.get_str('mech.push_channel_%s' % name) or '').strip() or default
                     for name, default in CHANNELS.items()},
    }


def push_sound(event, settings=None):
    """(channel_id, Android sound, iPhone sound) for a notification type."""
    settings = settings or {'channel': DEFAULT_CHANNEL, 'per_type': True, 'channels': dict(CHANNELS)}
    name = TYPE_SOUND.get(event, DEFAULT_SOUND) if settings['per_type'] else DEFAULT_SOUND
    android, ios = SOUNDS[name]
    channel = settings['channels'].get(name) or settings['channel']
    return channel, android, ios


def platform_blocks(event, settings=None):
    """The android and apns blocks of an FCM HTTP v1 message."""
    channel, android, ios = push_sound(event, settings)
    return {
        'android': {'priority': 'HIGH', 'notification': {'channel_id': channel, 'sound': android}},
        'apns': {'payload': {'aps': {'sound': ios}}},
    }
