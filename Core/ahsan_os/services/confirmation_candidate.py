"""Conservative batch confirmation language. Never execution authorization.

The feature-gated server handler independently validates owner, exact delivered
preview, payload, permissions and expiry under its owner lock.
"""
import re


def language(text):
    value = ' '.join(text.casefold().strip().rstrip('.!').split())
    affirmation = r'(?:confirmed all(?: of them)?|confirm all(?: of them)?|yes[, ]+confirm (?:them )?all|yes[, ]+do all of them)'
    modifier = r'(?:[, ]+(?:but )?(?:no time schedule is required|no schedule is required|no scheduling is required|without scheduling|no times? (?:is|are) needed))?'
    return value if re.fullmatch(affirmation + modifier, value) else None


def assess(text, payload, *, exact_context=False, owner_matches=False,
           unexpired=False, permissions_match=False, revisions_match=False,
           fingerprint_matches=False, quoted_or_forwarded=False, completed=False):
    guards = (exact_context, owner_matches, unexpired, permissions_match,
              revisions_match, fingerprint_matches)
    if quoted_or_forwarded or not all(guards):
        return 'clarify'
    normalized = language(text)
    if normalized is None:
        return 'unrecognized'
    if payload.get('operation') != 'commitment_batch':
        return 'clarify'
    items = payload.get('parameters', {}).get('items', [])
    allowed={'commitment_create','commitment_reschedule','commitment_cancel','commitment_complete','commitment_remove'}
    if not items or len(items) > 8 or any(i.get('operation') not in allowed for i in items):
        return 'clarify'
    modifier=any(phrase in normalized for phrase in ('no time', 'no schedule', 'no scheduling', 'without scheduling'))
    if modifier and any(i.get('operation')!='commitment_create' for i in items):
        return 'clarify'
    if modifier and any(
            i.get('parameters', {}).get('start') or i.get('parameters', {}).get('end') for i in items):
        return 'revised_preview_required'
    return 'existing_receipt_required' if completed else 'same_preview_confirmation_candidate'
