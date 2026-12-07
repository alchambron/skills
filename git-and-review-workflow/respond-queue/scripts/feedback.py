"""Project actionable human asks from the three published REST feedback feeds."""

import re


REVIEW_STATES = ('CHANGES_REQUESTED', 'COMMENTED')
DECISIVE = ('APPROVED', 'CHANGES_REQUESTED', 'DISMISSED')
EDIT = (
    r'add|address|adjust|avoid|bump|change|check|combine|cover|create|delete|document|drop|extract|fix|'
    r'give|guard|handle|isolate|keep|lift|limit|make|move|open|prefer|pull out|put|rebase|reduce|'
    r'refactor|remove|rename|replace|restore|retain|retest|revert|reuse|run|simplify|'
    r'skip|split|swap|test|update|use|validate|wrap|'
    r'ajouter|corriger|déplacer|enlever|extraire|mettre|modifier|renommer|remplacer|'
    r'réutiliser|séparer|supprimer|utiliser|vérifier'
)
ADDRESSEE = re.compile(r'^(?:question for )?(?:@alchambron|alexis)\b[\s,:-]*', re.I)
NOTE = re.compile(r'^(?:(?:nit(?:pick)?|non[- ]?blocking|suggestion|optional|suggestion non bloquante)\s*[:—-]\s*)+', re.I)
INFORMATION = re.compile(
    r'^(?:why\b(?! not\b)|how\b(?! about\b)|(?:what\b(?! about\b)|where|when|which|who)\b.*\?|'
    r'(?:can|could|would|will) (?:you|we) (?:please )?'
    r'(?:clarify|confirm|decide|describe|explain|share|tell|walk me through)\b|'
    r'(?:are|do|did|does|is|was|were|has|have)\b.*\?|'
    r'(?:pourquoi|comment|quelle?s?|où|quand)\b.*\?)', re.I,
)
REQUEST = re.compile(
    rf'^(?:(?:lgtm|looks good(?: to me)?)[,:—-]\s*)?'
    rf'(?:(?:please (?:consider )?|kindly |suggest(?:ion:)? |maybe |perhaps |svp )\s*)*(?:{EDIT})\b|'
    rf'\b(?:(?:please|could|can|would|should|must|il faudrait)\s+(?:not\s+)?|'
    rf'(?:need(?:s)?|have|has|ought|would like|would prefer) to (?:not )?)'
    rf'(?:(?:you|we|this|that|it)\s+)?(?:please\s+)?(?:{EDIT})\b|'
    rf'\b(?:would it (?:make sense|be better) to|consider)\s+(?:{EDIT})\b|'
    r'\b(?:can|could|should|must|needs? to)\b[^.?!]{0,80}\bbe\s+'
    r'(?:added|changed|covered|extracted|moved|removed|renamed|replaced|reused|split|updated)\b|'
    rf'\b(?:why not|what about|how about|i[’\']d)\s+(?:{EDIT})\b|'
    r'\b(?:missing|lacks?) (?:a |any |the )?(?:stories|story|tests?|coverage|validation|'
    r'error handling|guard|check|documentation)\b|'
    r'\b(?:adding|extracting|moving|renaming|replacing|reusing|using)\b.+\bwould\b|'
    r'\ba (?:name like|(?:\w+ ){0,3}(?:helper|constant|utility|function))\b.*\bwould\b|'
    rf'\b(?:peux-tu|pourrais-tu|pouvez-vous|est-ce que tu (?:peux|pourrais)) '
    rf'(?:stp )?(?:{EDIT})\b', re.I,
)
SPLIT = re.compile(
    r'\b(?:move|split|extract|pull out|put|lift|isolate)\b.+?\b(?:to|into|in|as|for|on)\s+'
    r'(?:its own|their own|another|a (?:new|separate|standalone|dedicated|follow[- ]?up))\s+(?:pr|pull request)\b|'
    r'\b(?:can|could|should|must|needs? to)\b[^.?!]{0,80}\bbe\s+(?:moved|split|extracted|pulled out|isolated)'
    r'\b.*?\b(?:to|into|in|as|for|on)\s+(?:its own|a (?:separate|standalone|dedicated))\s+(?:pr|pull request)\b|'
    r'\b(?:open|create|make|needs?|deserves?|should have)\s+'
    r'(?:its own|a (?:separate|standalone|dedicated))\s+(?:pr|pull request)\b', re.I,
)
NO_SPLIT = re.compile(r'\b(?:don[’\']t|do not|should not|never)\s+(?:split|move|extract|pull out|open|create)\b', re.I)
REVIEW_WRAPPER = re.compile(
    r'(?:(?:please )?(?:address|fix|resolve|review|see|look at|take a look at) '
    r'(?:the |my )?(?:(?:two|three|\d+) )?(?:inline|attached|review) (?:comments|findings|issues)|'
    r'see (?:below|inline))[.!]?', re.I,
)


def is_human(user, login='alchambron', *, is_known_bot):
    name = (user or {}).get('login') or ''
    return (bool(name) and user.get('type') == 'User' and name.casefold() != login.casefold()
            and not is_known_bot(user))


def classify(body):
    """Return request, question to Alexis, and explicit separate-PR signals."""
    content = re.sub(r'<!--.*?-->', '', body, flags=re.S)
    content = re.sub(r'^\s*>.*$', '', content, flags=re.M)
    suggestion = bool(re.search(r'^\s*```suggestion\b', content, re.M))
    content = re.sub(r'^\s*```[^\n]*\n.*?^\s*```[^\n]*$', '', content, flags=re.M | re.S)
    content = re.sub(r'^[ \t]*(?:[-*+][ \t]+|\d+[.)][ \t]+|#+[ \t]+)(?:\[[ x]\][ \t]+)?',
                     '\n\n', content, flags=re.M)
    content = re.sub(r'`[^`\n]+`', ' code ', content)
    actionable = suggestion
    question = False
    split = False
    for raw in re.split(r'(?<=[.!?])\s+|\n\s*\n|;\s*', content):
        clause = NOTE.sub('', ' '.join(raw.replace('**', '').split()))
        addressed = bool(ADDRESSEE.match(clause))
        clause = NOTE.sub('', ADDRESSEE.sub('', clause))
        if INFORMATION.match(clause):
            question |= addressed
            continue
        separate = bool(SPLIT.search(clause) and not NO_SPLIT.search(clause))
        actionable |= bool(REQUEST.search(clause) or separate)
        split |= separate
    return actionable, question, split


def feedback_key(row):
    source = 'review' if row['kind'] in REVIEW_STATES else row['kind']
    return f"{source}:{row['id']}"


def _item(row, kind, *, force=False, review_id=None):
    ident = row.get('id')
    if not isinstance(ident, int) or ident < 1:
        raise ValueError(f'{kind} feedback needs a positive GitHub ID')
    body = row.get('body') or ''
    ask, question, split = classify(body)
    if not (force or ask or question):
        return None
    date = row.get('submitted_at') if kind in REVIEW_STATES else max(
        row.get('created_at') or '', row.get('updated_at') or '')
    if not date or not row.get('html_url'):
        raise ValueError(f'{kind} feedback {ident} needs a date and URL')
    return dict(id=ident, kind=kind, date=date, url=row['html_url'], author=row['user']['login'],
                body=body, feedbackHead=row.get('original_commit_id') or row.get('commit_id'),
                reviewId=review_id, inReplyTo=(row.get('in_reply_to_id') or ident) if kind == 'inline' else None,
                splitRequested=split, decisionQuestion=question and not ask and not force)


def select_feedback(reviews, review_comments, issue_comments, login='alchambron', *, is_known_bot):
    """Keep each request independently and keep only current decisive change requests."""
    def human(row):
        return is_human(row.get('user'), login, is_known_bot=is_known_bot)

    by_review = {review['id']: review for review in reviews}
    by_author = {}
    current_reviews = sorted((r for r in reviews if human(r) and r.get('submitted_at')),
                             key=lambda r: (r['submitted_at'], r['id']))
    for review in current_reviews:
        if review['state'] in DECISIVE:
            by_author[review['user']['login'].casefold()] = review['id']

    items = {}
    inline_bodies = {}
    for kind, rows in (('inline', review_comments), ('comment', issue_comments)):
        for row in rows:
            if not human(row):
                continue
            review_id = row.get('pull_request_review_id') if kind == 'inline' else None
            if by_review.get(review_id, {}).get('state') == 'PENDING':
                continue
            item = _item(row, kind, review_id=review_id)
            if item:
                items[feedback_key(item)] = item
                if review_id and not item['decisionQuestion']:
                    key = (review_id, item['author'].casefold())
                    inline_bodies.setdefault(key, set()).add(' '.join(item['body'].split()))

    for review in current_reviews:
        kind, ident = review['state'], review['id']
        if kind not in REVIEW_STATES:
            continue
        force = kind == 'CHANGES_REQUESTED'
        if force and by_author[review['user']['login'].casefold()] != ident:
            continue
        item = _item(review, kind, force=force, review_id=ident)
        if not item:
            continue
        body = ' '.join(item['body'].split())
        linked = inline_bodies.get((ident, item['author'].casefold()), set())
        wrapper = bool(linked and (not body or body in linked or REVIEW_WRAPPER.fullmatch(body)))
        if not force and wrapper:
            continue
        item['reviewWrapper'] = wrapper
        if wrapper:
            item['splitRequested'] = False
        items[feedback_key(item)] = item
    return sorted(items.values(), key=lambda item: (item['date'], feedback_key(item)))
