"""Controller-owned resale and bulk work; persisted submissions never become work.

Native commands, classification, pricing and effect assessors are shared with
production_v1. Legacy global unresolved gates and its actor loops are not used.
"""
from copy import deepcopy
from datetime import timedelta
import json

from .store import CARD_LIMIT, encode
from .protocol import MAINTENANCE, delivery_command, delivery_response
from fc_access.production_v1.contracts import stamp
from fc_access.production_v1.bulk import parameters, classify, assess_effect as bulk_effect
from fc_access.production_v1.resale import assess_effect as resale_effect
from fc_access.production_v1.prices import CardKey
from . import weekly
from .semantic import search_refused

# Price-helper answers count only for 30 s (parse_helpers max_age), so only the newest
# commands can hold one; the runtime sends about one command every 2 s. Scanning the
# whole history read every command body of a 4.5 GB database: about 50 s after a quiet
# hour, long enough for the step's own fresh answers to age out (live 2026-12-06 01:23
# Romania: native_tick_required ~60 s after a verified win).
HELPER_TAIL = 5000


def shared_read(store, cid, op):
    saved=store.db.execute('SELECT body,state,result FROM c4_commands WHERE id=?',(cid,)).fetchone()
    if not saved or saved[1]!='DONE' or not saved[2]:raise ValueError('independent_read_required')
    c,v=json.loads(saved[0]),json.loads(saved[2])
    store.check_peer({k:c[k] for k in ('context','fences')})
    delivery_response(v,c,now=store.now())
    if c['schema']!=2 or c['operation']!=op or not v['result']['success']:raise ValueError('independent_read_required')
    return v


def retained_read(store, cid, op):
    """Historical evidence at its original observation time, never fresh authority.

    Only the confirmed-move chain below may use this across runtime fences.
    Current physical ownership, caps and helpers still use shared_read.
    """
    saved=store.db.execute('SELECT body,state,result FROM c4_commands WHERE id=?',(cid,)).fetchone()
    if not saved or saved[1]!='DONE' or not saved[2]:raise ValueError('retained_read_required')
    c,v=json.loads(saved[0]),json.loads(saved[2]);delivery_command(c)
    if c['schema']!=2 or c['operation']!=op or c['context']!=store.peer['context']:
        raise ValueError('retained_account_read_required')
    delivery_response(v,c,now=stamp(v['freshness']['observed_at']))
    if v['result']['success'] is not True:raise ValueError('retained_success_required')
    return c,v


def paid_terminal(store, win, target, paid):
    wins=[r for r in win['result']['auctions'] if r['trade_id']==target['trade_id'] and
          r['item']['item_id']==target['item_id'] and r['item']['definition_id']==target['definition_id']]
    bids=[json.loads(r[0]) for r in store.db.execute('SELECT a.body FROM c4_attempts a JOIN c4_tombstones t ON t.command_id=a.id')]
    if len(wins)!=1 or wins[0]['trade_state']!='closed' or wins[0]['bid_state']!='highest' or wins[0]['native_is_won'] is not True or wins[0]['expires']>0 or wins[0]['current_bid']!=paid or not any(b['candidate']['target']==target and b['params']['amount']==paid for b in bids):
        raise ValueError('paid_terminal_win_required')


def confirmed_move(store, target):
    """Reparse consumed move and independent effect, not its state/ACK alone."""
    rows=store.db.execute("""SELECT body,before_read,state,at,dispatched_at,completed_at,proof
        FROM c4_work WHERE json_extract(body,'$.operation')='move'
        AND json_extract(body,'$.params.item_id')=?""",(target['item_id'],)).fetchall()
    if len(rows)!=1:return None
    body,before,state,at,dispatched,completed,proof=rows[0]
    if state!='CONFIRMED' or not all((dispatched,completed,proof)):return None
    c=json.loads(body);delivery_command(c);p=c['params']
    if c['context']!=store.peer['context'] or {k:p[k] for k in target}!=target:
        raise ValueError('move_account_identity_mismatch')
    if not store.db.execute('SELECT 1 FROM c4_tombstones WHERE command_id=?',(c['id'],)).fetchone():
        raise ValueError('move_dispatch_lineage_required')
    wc,win=retained_read(store,p['win_read_id'],'watched');paid_terminal(store,win,target,p['paid'])
    oc,owned=retained_read(store,p['owned_read_id'],'owned_item')
    if not stamp(at)<=stamp(dispatched)<=stamp(completed) or any(
        not 0<=(stamp(dispatched)-stamp(v['freshness']['network_at'])).total_seconds()<=30 for v in (win,owned)):
        raise ValueError('move_original_fresh_chronology_required')
    if owned!=json.loads(before) or any(x['fences']!=c['fences'] for x in (wc,oc)):
        raise ValueError('move_original_read_lineage_required')
    if sum(i['item_id']==target['item_id'] and i['definition_id']==target['definition_id'] and
           i['last_sale_price']==p['paid'] and i['untradeable'] is False for i in owned['result']['items'])!=1:
        raise ValueError('move_original_paid_ownership_required')
    after=json.loads(proof)['after'];ac,av=retained_read(store,after['command_id'],'transfer_list')
    if av!=after or av['coverage']['complete'] is not True or ac['fences']!=c['fences'] or stamp(av['freshness']['network_at'])<stamp(completed):
        raise ValueError('independent_confirmed_move_inventory_required')
    # The proving read follows the move (observed after it completed), so only commands queued
    # after the move's own row can count. Reading the whole history scanned every command body
    # of a 4.5 GB database: ~47 s cold before a listing (live 2026-12-06 11:10 Romania, a
    # missing-diagnostics stop right after it).
    start=store.db.execute('SELECT rowid FROM c4_commands WHERE id=?',(c['id'],)).fetchone()
    if not start:raise ValueError('independent_confirmed_move_effect_required')
    for cid, in store.db.execute("""SELECT id FROM c4_commands WHERE rowid>? AND state='DONE'
        AND json_extract(body,'$.operation')='unassigned'
        AND json_extract(body,'$.fences.owner')=? AND json_extract(result,'$.result.success')=1""",(start[0],c['fences']['owner'])):
        uc,uv=retained_read(store,cid,'unassigned');observed=stamp(uv['freshness']['network_at'])
        if uc['fences']!=c['fences'] or not stamp(completed)<=observed<=stamp(av['freshness']['network_at'])+timedelta(seconds=30):continue
        if resale_effect(c,av,uv,at=stamp(at),claimed=stamp(dispatched),completed=stamp(completed),before=target['trade_id'])[0]:
            return dict(command=c,win=win)
    raise ValueError('independent_confirmed_move_effect_required')


# Card-by-card relisting is bounded per maintenance pass (about 5 requests each).
RELIST_CARDS_PER_PASS=10
# A read this long after a relist completed can prove that it had no effect.
NO_EFFECT_SECONDS=60
# One card takes about 20 s (26 s at most, live 2026-11-22): none is started when a
# live auction ends sooner than this; the rest of the cards follow in the next pass.
RELIST_CARD_WINDOW=45


def refused(v):
    """EA refused a maintenance write unauthenticated: the response is a failure
    and every request it sent returned HTTP 401 (signed out). EA did not carry it
    out. Any other failure (no response, timeout, mixed or other statuses) stays
    unknown."""
    try:
        r = v['result']
        network = r['network']
        return (r['success'] is False and r.get('status') == 401 and isinstance(network, list) and network and
                all(type(n) is dict and n.get('status') == 401 for n in network))
    except (KeyError, TypeError):
        return False


def refused_locally(v):
    """The page refused a write before any EA request: its preconditions failed, it
    sent nothing (no network entry, no request) and spent no EA round trip. EA did not
    carry it out. Anything with a request, a status or a round trip stays unknown."""
    try:
        r = v['result']
        return (r['success'] is False and r.get('error') == 'invalid_preconditions' and r.get('status') is None and
                r.get('network') == [] and v['freshness'].get('request_count') == 0 and
                (v.get('timing') or {}).get('ea_rtt_ms') == 0)
    except (KeyError, TypeError, AttributeError):
        return False


def throttled(v):
    """EA answered a write with throttle statuses only (429, 426, 5xx). It says nothing
    about the effect: the cards go again only after a later read proves there was none."""
    try:
        r = v['result']
        network = r['network']
        return (r['success'] is False and isinstance(network, list) and bool(network) and
                all(type(n) is dict and search_refused((n.get('status'),)) for n in network))
    except (KeyError, TypeError):
        return False


def action(c, before):
    op,p=c['operation'],c['params']
    if op=='clear_lost':return encode([c['context']['account'],op,sorted((t['trade_id'],t['item_id'],t['definition_id']) for t in p['targets'])])
    if op in {'move','list'}:key=[p['trade_id'],p['item_id'],p['definition_id']]
    else:
        targets=set(p['expected_item_ids'])
        key=sorted((r['trade_id'],r['item']['item_id']) for r in before['result']['auctions'] if r['item']['item_id'] in targets)
    return encode([c['context']['account'],op,key])


def validate(store, c):
    """Trusted intent creation and dispatch both recheck independent evidence."""
    op,p=c['operation'],c['params']
    if not store.write_authority or op not in MAINTENANCE or not store.running():raise ValueError('work_authority_required')
    store.check_peer({k:c[k] for k in ('context','fences')})
    if op=='clear_lost':
        from .lost_targets import parameters as lost_parameters,consumed
        before=shared_read(store,p['before_read_id'],'watched')
        if not p['targets'] or lost_parameters(before)!=p:raise ValueError('lost_target_membership_mismatch')
        if any((t['trade_id'],t['item_id'],t['definition_id']) in consumed(store,exclude=c['id']) for t in p['targets']):
            raise ValueError('consumed_lost_target_generation')
        return before
    if op in {'clear_sold','relist_all'}:
        before=shared_read(store,p['before_read_id'],'transfer_list')
        if parameters(before,op)!=p:raise ValueError('bulk_membership_mismatch')
        targets=set(p['expected_item_ids'])
        generations={(r['item']['item_id'],r['trade_id']) for r in before['result']['auctions'] if r['item']['item_id'] in targets}
        for cid,body,prior in store.db.execute('SELECT id,body,before_read FROM c4_work WHERE id!=?',(c['id'],)):
            previous,observation=json.loads(body),json.loads(prior)
            if previous['operation']!=op:continue
            used=set(previous['params']['expected_item_ids'])
            if generations & {(r['item']['item_id'],r['trade_id']) for r in observation['result']['auctions'] if r['item']['item_id'] in used}:
                raise ValueError('consumed_bulk_generation')
        return before
    row=store.db.execute("SELECT body FROM c4_members WHERE trade_id=? AND state='PENDING_WIN'",(p['trade_id'],)).fetchone()
    if not row and op=='list':return validate_relist(store,c)
    if not row:raise ValueError('known_win_required')
    member=json.loads(row[0]);t=member['target']
    markup=getattr(store,'list_markup',0) if p.get('duration')==3600 and 'starting_bid' in p else 0
    held=book_of(store,p['item_id'],p['paid'])=='weekly'
    if held:
        # A weekly card: +weekly_markup after tax on what we paid, one tick start, never repriced.
        # Never below +markup on the cost; at most a tick or two above it, or the flip price when
        # the card was won far under its low.
        w=getattr(store,'weekly_markup',0.20);price=p['buy_now_price']
        if (t!={k:p[k] for k in ('trade_id','item_id','definition_id')} or p.get('duration')!=3600 or 'starting_bid' not in p or
                price<weekly.target_price(p['paid'],w) or
                not (weekly.price_allowed(price,p['paid'],w) or member['resale_price']<=price<=member['resale_price']+markup)):
            raise ValueError('stored_policy_required')
    elif t!={k:p[k] for k in ('trade_id','item_id','definition_id')} or not member['resale_price']<=p['buy_now_price']<=member['resale_price']+markup:
        raise ValueError('stored_policy_required')
    # Re-establish terminal physical ownership and cost at dispatch. There is no
    # inference from HTTP success, a balance delta or a market comparable.
    moved=confirmed_move(store,t) if op=='list' else None
    if moved:
        win=moved['win']
        if win['command_id']!=p['win_read_id'] or moved['command']['params']['paid']!=p['paid']:
            raise ValueError('confirmed_move_terminal_lineage_required')
    else:win=shared_read(store,p['win_read_id'],'watched')
    paid_terminal(store,win,t,p['paid'])
    before=shared_read(store,p['owned_read_id'],'owned_item' if op=='move' else 'transfer_list')
    items=before['result']['items'] if op=='move' else [r['item'] for r in before['result']['auctions'] if r['trade_state']=='inactive' and r['current_bid']==0]
    matches=[i for i in items if i['item_id']==t['item_id'] and i['definition_id']==t['definition_id'] and i['untradeable'] is False and i['last_sale_price']==p['paid']]
    if len(matches)!=1 or op=='list' and not before['coverage']['complete']:raise ValueError('physical_paid_ownership_required')
    if op=='move':
        inv=store.db.execute("SELECT id FROM c4_commands WHERE state='DONE' AND json_extract(body,'$.operation')='transfer_list' ORDER BY rowid DESC LIMIT 1").fetchone()
        pile=shared_read(store,inv[0],'transfer_list') if inv else None
        if not pile or not pile['coverage']['complete'] or len(pile['result']['auctions'])>=CARD_LIMIT or any(r['item']['item_id']==p['item_id'] for r in pile['result']['auctions']):raise ValueError('move_capacity_required')
    # A listing may start at the card's low (config.list_start 'low'); never above it
    # unless it is the one-tick start below the buy-now.
    listing_rules(store,p,t['definition_id'],start_limit=member['resale_price'] if getattr(store,'list_start','tick')=='low' and not held else None)
    return before


def book_of(store, item_id, paid):
    """'weekly' or 'flip' as recorded when the card was first handled, else None."""
    try:row=store.db.execute('SELECT book,paid FROM c4_books WHERE item_id=?',(item_id,)).fetchone()
    except Exception:return None
    if not row:return None
    if row[1]!=paid:raise ValueError('book_paid_mismatch')
    return row[0]


def expired_cards(v):
    """(item, trade) of every expired listing without a bid in a transfer-list read."""
    return [(r['item']['item_id'],r['trade_id']) for r in v['result']['auctions']
            if r['trade_state']=='expired' and r['current_bid']==0]


def relisted_card(before,p):
    """The one expired listing a card relist targets, or None."""
    rows=[r for r in before['result']['auctions'] if r['item']['item_id']==p['item_id']]
    if len(rows)!=1:return None
    r=rows[0]
    if (r['trade_id']!=p['trade_id'] or r['trade_state']!='expired' or r['current_bid']!=0 or
            r['item']['definition_id']!=p['definition_id'] or r['item']['untradeable'] is not False or
            r['item']['last_sale_price']!=p['paid']):return None
    return r


def validate_relist(store,c):
    """Card-by-card relist: the same card, still expired under the same trade id
    in a complete transfer-list read, listed again at its own buy-now price."""
    p=c['params']
    before=shared_read(store,p['owned_read_id'],'transfer_list')
    if not before['coverage']['complete'] or p['win_read_id']!=p['owned_read_id']:raise ValueError('relist_card_required')
    r=relisted_card(before,p)
    if r is None or p['buy_now_price']!=r['buy_now_price']:raise ValueError('relist_card_required')
    listing_rules(store,p,p['definition_id'])
    return before


def listing_rules(store,p,definition_id,start_limit=None):
    caps=shared_read(store,p['caps_read_id'],'caps')['result']['caps']
    if caps['definition_id']!=definition_id or not caps['minimum']<=p['starting_bid']<p['buy_now_price']<=caps['maximum'] or p['duration']!=3600:raise ValueError('native_caps_required')
    probes={}
    tail=store.db.execute('SELECT coalesce(max(rowid),0) FROM c4_commands').fetchone()[0]-HELPER_TAIL
    for cid, in store.db.execute("SELECT id FROM c4_commands WHERE rowid>? AND state='DONE' AND json_extract(body,'$.operation')='price_helpers'",(tail,)):
        try:v=shared_read(store,cid,'price_helpers')
        except ValueError:continue
        probes.update(((r['direction'],r['value']),r['price']) for r in v['result']['probes'])
    start,price=p['starting_bid'],p['buy_now_price']
    one_tick=(probes.get(('below',price))==start and probes.get(('above',start))==price and
              probes.get(('above',probes.get(('below',start))))==start)
    # Start at the low: both prices native ticks (reciprocal page answers), start below
    # the buy-now and at most the low.
    at_low=(start_limit is not None and start<price and start<=start_limit and
            probes.get(('above',probes.get(('below',price))))==price and
            probes.get(('above',probes.get(('below',start))))==start)
    if not (one_tick or at_low):
        raise ValueError('native_tick_required')


def authorize(store,c):
    row=store.db.execute('SELECT body,action,state FROM c4_work WHERE id=?',(c['id'],)).fetchone()
    if not row or json.loads(row[0])!=c or row[2]!='INTENT':raise ValueError('durable_work_intent_required')
    before=validate(store,c)
    if row[1]!=action(c,before) or store.db.execute('SELECT 1 FROM c4_tombstones WHERE action=?',(row[1],)).fetchone():raise ValueError('possibly_sent_no_replay')
    return row[1]


class Work:
    def __init__(self,controller):
        self.c=controller;self.s=controller.store
        self.s.db.executescript('''
          CREATE TABLE IF NOT EXISTS c4_work(id TEXT PRIMARY KEY,action TEXT UNIQUE NOT NULL,
            body TEXT NOT NULL,before_read TEXT NOT NULL,state TEXT NOT NULL,at TEXT NOT NULL,
            dispatched_at TEXT,completed_at TEXT,proof TEXT);
          CREATE TABLE IF NOT EXISTS c4_maintenance(singleton INTEGER PRIMARY KEY CHECK(singleton=1),next_due TEXT NOT NULL);
          CREATE TRIGGER IF NOT EXISTS c4_work_immutable BEFORE UPDATE OF id,action,body,before_read,at ON c4_work
            BEGIN SELECT RAISE(ABORT,'immutable_work_intent'); END;
          CREATE TABLE IF NOT EXISTS c4_work_rejected(id TEXT PRIMARY KEY,action TEXT NOT NULL,body TEXT NOT NULL,
            before_read TEXT NOT NULL,state TEXT NOT NULL,at TEXT NOT NULL,dispatched_at TEXT,completed_at TEXT,
            proof TEXT,rejected_at TEXT NOT NULL,response TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS c4_tombstones_rejected(action TEXT NOT NULL,command_id TEXT PRIMARY KEY);
          CREATE TABLE IF NOT EXISTS c4_books(item_id TEXT PRIMARY KEY,book TEXT NOT NULL,definition_id INTEGER NOT NULL,
            paid INTEGER NOT NULL,at TEXT NOT NULL,detail TEXT NOT NULL);
          CREATE TRIGGER IF NOT EXISTS c4_books_immutable BEFORE UPDATE ON c4_books
            BEGIN SELECT RAISE(ABORT,'immutable_book'); END;
        ''')
        with self.s.lock,self.s.db:
            interval=timedelta(seconds=self.c.config.relist_interval)
            self.s.db.execute('INSERT OR IGNORE INTO c4_maintenance VALUES(1,?)',((self.s.now()+interval).isoformat(),))
            # A shorter configured interval pulls a later stored slot in; it never
            # makes a slot earlier than one interval from now (no catch-up burst).
            due=stamp(self.s.db.execute('SELECT next_due FROM c4_maintenance').fetchone()[0])
            if due>self.s.now()+interval:
                self.s.db.execute('UPDATE c4_maintenance SET next_due=?',((self.s.now()+interval).isoformat(),))
            self.s.db.execute("UPDATE c4_work SET state='UNKNOWN' WHERE state IN ('INTENT','SUBMITTED','ACKNOWLEDGED')")
        self.inventory=None
        self.relist_retry=False  # the last pass left a relist owed (unclear read or fallback)
        # The relist all EA refused: its command and its cards, which go one by one.
        # In memory only: after a restart the first try is relist all again.
        self.fallback=None

    def checkpoint(self, stage):
        """Process-fault injection boundary; no runtime work."""

    def status(self):
        return dict(next_relist_due=self.s.db.execute('SELECT next_due FROM c4_maintenance').fetchone()[0],
            operations=[dict(command_id=cid,operation=json.loads(body)['operation'],state=state,
                intent=json.loads(body),proof=json.loads(proof) if proof else None)
                for cid,body,state,proof in self.s.db.execute('SELECT id,body,state,proof FROM c4_work')])

    def recover_bulk(self):
        # Submitted records supply read-only recovery inputs, never replay work.
        # Writes EA refused with 401 are released first, whatever their order
        # (no I/O); then recovery is bounded to one operation.
        for (cid,) in self.s.db.execute("""SELECT id FROM c4_work WHERE state!='CONFIRMED'
            AND dispatched_at IS NOT NULL ORDER BY rowid""").fetchall():
            self.release_refused(cid)
        # A settled intent that provably never reached the queue is released here too: the
        # next bulk write may cover other cards, a new action that never looks at the old
        # one (live 2026-12-20: a relist all cut off by a stop blocked every later relist).
        for (cid,) in self.s.db.execute("""SELECT id FROM c4_work WHERE state='UNKNOWN'
            AND dispatched_at IS NULL ORDER BY rowid""").fetchall():
            self.release_unsent(cid)
        row=self.s.db.execute("""SELECT id FROM c4_work WHERE state!='CONFIRMED'
            AND dispatched_at IS NOT NULL AND json_extract(body,'$.operation') IN ('clear_sold','relist_all','clear_lost')
            ORDER BY rowid LIMIT 1""").fetchone()
        if row:self.reconcile(row[0])

    def pile(self):
        v=self.c._read('transfer_list')
        if not v['coverage']['complete']:raise ValueError('complete_inventory_required')
        self.inventory=v
        return v

    def moved(self,member):
        try:return confirmed_move(self.s,member['target'])
        except (ValueError,KeyError,TypeError):return None

    def state(self,cid):
        row=self.s.db.execute('SELECT state FROM c4_work WHERE id=?',(cid,)).fetchone()
        return row[0] if row else None

    def release_refused(self,cid,response=None):
        """A maintenance write EA refused with HTTP 401 had no effect: move it, its
        possibly-sent marker and EA's response to the rejected archive so a later
        pass may attempt the same action again. Writes with an unknown outcome
        are never released."""
        s=self.s
        stored=s.db.execute('SELECT result FROM c4_commands WHERE id=?',(cid,)).fetchone()
        stored=json.loads(stored[0]) if stored and stored[0] else None
        evidence=stored if refused(stored) else response if refused(response) else None
        if evidence is None:return False
        return self._archive(cid,evidence,'WRITE_REFUSED',status=401)

    def release_local(self,cid,response=None):
        """A write the page refused before any EA request (live 2026-12-04: three moves of
        won cards with a start below one tick) had no effect: archived like a refused write
        so a later pass may attempt the action again."""
        stored=self.s.db.execute('SELECT result FROM c4_commands WHERE id=?',(cid,)).fetchone()
        stored=json.loads(stored[0]) if stored and stored[0] else None
        evidence=stored if refused_locally(stored) else response if refused_locally(response) else None
        if evidence is None:return False
        return self._archive(cid,evidence,'WRITE_REFUSED_LOCALLY',reason='PAGE_PRECONDITIONS')

    def release_unsent(self,cid):
        """A maintenance intent the store withdrew at admission (its dispatch-time
        recheck failed) was never claimed: no possibly-sent marker, no dispatch
        time, nothing handed to the page. It is archived like a refused write so
        a later pass may attempt the action again (live 2026-11-21: a won card's
        move was withdrawn and the card sat in Transfer Targets for hours)."""
        s=self.s
        row=s.db.execute('SELECT dispatched_at,state,completed_at FROM c4_work WHERE id=?',(cid,)).fetchone()
        # Only settled work: dispatch marks its intent UNKNOWN after the executor returns.
        if not row or row[0] is not None or row[1]!='UNKNOWN':return False
        if s.db.execute('SELECT 1 FROM c4_tombstones WHERE command_id=?',(cid,)).fetchone():return False
        if s.db.execute("SELECT 1 FROM c4_events WHERE id=? AND kind='CLAIMED'",(cid,)).fetchone():return False
        command=s.db.execute('SELECT state FROM c4_commands WHERE id=?',(cid,)).fetchone()
        if command is None:
            # Never queued (live 2026-12-15: the local service refused a won card's move
            # before inserting it, 0 EA requests, and the card sat in Transfer Targets):
            # the executor returned (completed_at), no command row or event exists for the
            # page to claim, and a late enqueue or claim needs this work in INTENT, which it
            # never is again. Intent-only work without a reply (a crash before the queue)
            # stays consumed, as the process acceptance requires.
            if row[2] is None:return False
            # The queue writes its INTENT event with the row; UNCERTAIN alone is the
            # executor's no-op mark on a command that was never inserted.
            if s.db.execute("SELECT 1 FROM c4_events WHERE id=? AND kind!='UNCERTAIN'",(cid,)).fetchone():return False
            return self._archive(cid,dict(reason='NOT_ENQUEUED'),'WRITE_UNSENT',reason='NOT_ENQUEUED')
        # Queued: the explicit withdrawal, or a command that can never be claimed.
        if command[0]!='UNKNOWN':return False
        if s.db.execute("SELECT 1 FROM c4_events WHERE id=? AND kind='ADMISSION_WITHDRAWN'",(cid,)).fetchone():
            return self._archive(cid,dict(reason='ADMISSION_WITHDRAWN'),'WRITE_UNSENT',reason='ADMISSION_WITHDRAWN')
        # claim() is the only hand-off to the page: it takes WAITING commands only and writes
        # CLAIMED (with the tombstone and dispatched_at checked above) in one transaction, and
        # enqueue writes the WAITING row with its INTENT event. A settled command that went
        # from the queue to UNKNOWN with that trail and nothing after it never reached the page
        # and never can (live 2026-12-21: Edge restarted while a won card's listing waited in
        # the queue; the unlisted card had no bulk proof and blocked every relist for 40 min).
        if row[2] is None:return False
        kinds={k for (k,) in s.db.execute('SELECT kind FROM c4_events WHERE id=?',(cid,))}
        if 'INTENT' not in kinds or not kinds<={'INTENT','UNCERTAIN'}:return False
        return self._archive(cid,dict(reason='NEVER_CLAIMED'),'WRITE_UNSENT',reason='NEVER_CLAIMED')

    def release_no_effect(self,after):
        """A relist gives every listed card a new trade id. An unconfirmed relist
        whose every target is still expired under its original trade id in a
        complete transfer-list read taken a minute or more after it completed
        provably had no effect; it is archived so the cards can be relisted
        (live 2026-11-22: EA answered a relist with HTTP 426 and the unknown
        write blocked every later relist of those cards for an hour)."""
        if not after['coverage']['complete']:return 0
        at=stamp(after['freshness']['network_at'])
        now={r['item']['item_id']:r for r in after['result']['auctions']}
        released=0
        for cid,body,prior,completed in self.s.db.execute("""SELECT id,body,before_read,completed_at FROM c4_work
            WHERE state!='CONFIRMED' AND dispatched_at IS NOT NULL
            AND json_extract(body,'$.operation') IN ('relist_all','list') ORDER BY rowid""").fetchall():
            if not completed or at<stamp(completed)+timedelta(seconds=NO_EFFECT_SECONDS):continue
            c=json.loads(body);old={r['item']['item_id']:r for r in json.loads(prior)['result']['auctions']}
            if c['operation']=='list':
                # Only a card relist (an expired listing), never a won card's listing.
                if relisted_card(json.loads(prior),c['params']) is None:continue
                targets=[c['params']['item_id']]
            else:targets=c['params']['expected_item_ids']
            if targets and all(i in old and i in now and now[i]['trade_id']==old[i]['trade_id'] and
                               now[i]['trade_state']=='expired' for i in targets):
                if self._archive(cid,dict(reason='RELIST_NO_EFFECT',after_read=after['command_id']),'WRITE_NO_EFFECT',
                                 reason='RELIST_NO_EFFECT'):released+=1
        return released

    def relist(self,before):
        """Relist all first; the cards of a relist all EA refused go one by one (user
        2026-12-13), once a read proves the refused one had no effect. Every later slot
        starts with relist all again. True when confirmed or handled card by card."""
        if self.c.config.card_relist:self.relist_cards(before);return True
        f=self.fallback
        if f:
            self.release_no_effect(before)
            row=self.s.db.execute('SELECT state,completed_at FROM c4_work WHERE id=?',(f['id'],)).fetchone()
            if row is None:
                # A card tried once leaves the set, listed or not; the rest of the set
                # follows in the next pass. Cards expired since then wait for relist all.
                self.relist_cards(before,f['cards'])
                if any(k in f['cards'] for k in expired_cards(before)):self.owe_relist()
                else:self.fallback=None
                return True
            if row[0]!='CONFIRMED' and stamp(before['freshness']['network_at'])<stamp(row[1])+timedelta(seconds=NO_EFFECT_SECONDS):
                self.owe_relist();return False
            self.fallback=None  # it took effect after all, or cannot be proven: as before
        if self.bulk('relist_all'):return True
        row=self.s.db.execute("""SELECT w.id,w.before_read,c.result FROM c4_work w JOIN c4_commands c ON c.id=w.id
            WHERE w.state!='CONFIRMED' AND w.dispatched_at IS NOT NULL AND w.completed_at IS NOT NULL
            AND json_extract(w.body,'$.operation')='relist_all' ORDER BY w.rowid DESC LIMIT 1""").fetchone()
        cards=set(expired_cards(json.loads(row[1]))) if row and row[2] and throttled(json.loads(row[2])) else set()
        if cards & set(expired_cards(before)):
            self.fallback=dict(id=row[0],cards=cards);self.owe_relist()
            self.c.journal.metric(None,'RELIST_FALLBACK',command_id=row[0],cards=len(cards),
                                  status=json.loads(row[2])['result'].get('status'))
        return False

    def owe_relist(self):
        """The slot stays due, also while holding (the next pass comes in 30 s)."""
        self.relist_retry=True
        with self.s.lock,self.s.db:self.s.db.execute('UPDATE c4_maintenance SET next_due=?',(self.s.now().isoformat(),))

    def relist_cards(self,before,only=None):
        """Card by card (config.card_relist, or the cards ``only`` of a refused relist
        all): each expired listing is listed again on its own at its buy-now price,
        bounded per pass. A card whose earlier relist is still unresolved waits; one
        that cannot be listed is skipped. With ``only``, a tried card leaves the set,
        and an unconfirmed listing empties it (the next slot starts with relist all
        again): never a burst of refused writes."""
        self.release_no_effect(before)
        listed=0
        for r in [x for x in before['result']['auctions'] if x['trade_state']=='expired' and x['current_bid']==0]:
            if listed>=RELIST_CARDS_PER_PASS:break
            if only is not None:
                if (r['item']['item_id'],r['trade_id']) not in only:continue
                soonest=self.c._soonest_end()
                if soonest is not None and soonest<RELIST_CARD_WINDOW:break
                only.discard((r['item']['item_id'],r['trade_id']))
            t=dict(trade_id=r['trade_id'],item_id=r['item']['item_id'],definition_id=r['item']['definition_id'])
            pending=self.s.db.execute("""SELECT 1 FROM c4_work WHERE json_extract(body,'$.operation')='list'
                AND json_extract(body,'$.params.trade_id')=? AND json_extract(body,'$.params.item_id')=?""",
                (t['trade_id'],t['item_id'])).fetchone()
            if pending:continue
            if r['item']['last_sale_price']<=0 or r['item']['untradeable'] is not False:
                self.c.journal.metric(None,'RELIST_CARD_SKIPPED',target=t,reason='NO_PAID_PRICE');continue
            try:
                rules=self.c.prices.load(key=CardKey(t['definition_id']))
                pair=rules.validate_listing(r['buy_now_price'])
                if pair.status!='LISTABLE':
                    self.c.journal.metric(None,'RELIST_CARD_SKIPPED',target=t,reason=pair.reason);continue
                pile=self.pile()  # the page lists only from a fresh complete read
                if relisted_card(pile,dict(t,paid=r['item']['last_sale_price'])) is None:continue
                params=dict(**t,paid=r['item']['last_sale_price'],owned_read_id=pile['command_id'],
                            win_read_id=pile['command_id'],caps_read_id=rules.caps_read_id,
                            starting_bid=pair.starting_bid,buy_now_price=r['buy_now_price'],duration=3600)
                cid=self.dispatch('list',params)
            except (ValueError,TimeoutError) as error:
                from .controller import error_code
                self.c.journal.metric(None,'RELIST_CARD_SKIPPED',target=t,reason=error_code(error));continue
            listed+=1
            self.c.journal.metric(None,'RELIST_CARD',target=t,buy_now_price=r['buy_now_price'],
                                  state=self.state(cid))
            if only is not None and self.state(cid)!='CONFIRMED':only.clear();break
        return listed

    def released(self,cid,response=None):
        return self.release_refused(cid,response) or self.release_local(cid,response) or self.release_unsent(cid)

    def _archive(self,cid,evidence,kind,**fields):
        s=self.s
        with s.lock,s.db:
            row=s.db.execute('SELECT id,action,body,before_read,state,at,dispatched_at,completed_at,proof FROM c4_work WHERE id=?',(cid,)).fetchone()
            if not row or row[4]=='CONFIRMED':return False
            s.db.execute('INSERT OR REPLACE INTO c4_work_rejected VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                         (*row,s.now().isoformat(),encode(evidence)))
            for t in s.db.execute('SELECT action,command_id FROM c4_tombstones WHERE command_id=?',(cid,)).fetchall():
                s.db.execute('INSERT OR REPLACE INTO c4_tombstones_rejected VALUES(?,?)',t)
            s.db.execute('DELETE FROM c4_tombstones WHERE command_id=?',(cid,))
            s.db.execute('DELETE FROM c4_work WHERE id=?',(cid,))
        self.c.journal.metric(None,kind,operation=json.loads(row[2])['operation'],command_id=cid,**fields)
        return True

    def dispatch(self,op,params):
        self.s.require_supervision()
        c=(self.c.adapter if op=='clear_lost' else self.c.native).envelope(self.c.ids(),op,params);s=self.s
        self.checkpoint('before_intent')
        with s.lock,s.db:
            before=validate(s,c);key=action(c,before)
            s.db.execute("INSERT INTO c4_work(id,action,body,before_read,state,at) VALUES(?,?,?,?,'INTENT',?)",
                (c['id'],key,encode(c),encode(before),s.now().isoformat()))
        self.checkpoint('intent')
        v=None
        try:
            # The HTTP/native claim consumes a tombstone before dispatch. No
            # transaction or account data lock spans this synchronous I/O.
            v=delivery_response(self.c.adapter.executor.execute(c),c,now=s.now())
            outcome='ACKNOWLEDGED' if (v['success'] if c['schema']==4 else v['result']['success']) else 'UNKNOWN'
        except Exception:outcome='UNKNOWN'
        self.checkpoint('reply')
        with s.lock,s.db:
            s.db.execute('UPDATE c4_work SET state=?,completed_at=? WHERE id=?',(outcome,s.now().isoformat(),c['id']))
        self.c.journal.invalidate_inventory()
        if outcome!='ACKNOWLEDGED' and self.released(c['id'],v):return c['id']
        self.reconcile(c['id'])
        return c['id']

    def reconcile(self,cid):
        s=self.s
        row=s.db.execute('SELECT body,before_read,state,at,dispatched_at,completed_at,proof FROM c4_work WHERE id=?',(cid,)).fetchone()
        if not row or row[2]=='CONFIRMED':return bool(row)
        if self.released(cid):return False
        c,before=json.loads(row[0]),json.loads(row[1]);op,p=c['operation'],json.loads(row[0])['params']
        if c['context']!=self.c.adapter.context:raise ValueError('wrong_recovery_context')
        if not row[4]:return False # Intent-only progress is never submitted work.
        try:
            if op=='clear_lost':return self.reconcile_lost(cid,c,before,row)
            after=self.pile();at=stamp(after['freshness']['network_at'])
            if after['command_id'] in {cid,before['command_id']} or at<stamp(row[5] or row[4]):return False
            if op in {'clear_sold','relist_all'}:
                classify(after)
                prior=json.loads(row[6]) if row[6] else {}
                proven,incompatible=bulk_effect(c,before,after,dispatched=stamp(row[4]),completed=stamp(row[5] or row[4]),incompatible=prior.get('incompatible',False))
            else:
                owned=self.c._read('unassigned') if op=='move' else None
                if owned and stamp(owned['freshness']['network_at'])<stamp(row[4]):return False
                prior=next((r['trade_id'] for r in before['result']['auctions'] or [] if r['item']['item_id']==p['item_id']),p['trade_id'])
                proven,_=resale_effect(c,after,owned,at=stamp(row[3]),claimed=stamp(row[4]),completed=stamp(row[5]) if row[5] else None,before=prior)
                incompatible=False
            self.checkpoint('readback')
            with s.lock,s.db:
                s.db.execute('UPDATE c4_work SET state=?,proof=? WHERE id=?',
                    ('CONFIRMED' if proven else 'UNKNOWN',encode(dict(after=after,incompatible=incompatible)),cid))
            self.checkpoint('confirmation')
            return proven
        except (ValueError,TimeoutError):return False

    def reconcile_lost(self,cid,c,before,record):
        from .lost_targets import effect
        after=self.c._read('watched')
        if after['command_id']==before['command_id'] or stamp(after['freshness']['network_at'])<stamp(record[5] or record[4]):return False
        proven=effect(c,before,after)
        result=self.s.result(cid)
        mode='NATIVE_ACK_AND_READBACK' if result and result.get('success') is True else 'CURRENT_ABSENCE_AFTER_UNKNOWN'
        with self.s.lock,self.s.db:
            self.s.db.execute('UPDATE c4_work SET state=?,proof=? WHERE id=?',
                ('CONFIRMED' if proven else 'UNKNOWN',encode(dict(after=after,mode=mode)),cid))
        return proven

    def clear_lost(self,before):
        """One fresh exact cleanup, or read-only reconciliation; never replay."""
        from .lost_targets import parameters,consumed
        self.s.require_supervision()
        p=parameters(before)
        if not p['targets']:return before
        used=consumed(self.s)
        if any((t['trade_id'],t['item_id'],t['definition_id']) in used for t in p['targets']):return None
        cid=self.dispatch('clear_lost',p)
        row=self.s.db.execute('SELECT state,proof FROM c4_work WHERE id=?',(cid,)).fetchone()
        return json.loads(row[1])['after'] if row and row[0]=='CONFIRMED' else None

    def lost_at_capacity(self):
        """clear_lost only when fewer than config.watch_reserve native watch-list
        slots are free (default 1: at or over capacity)."""
        from .watch_capacity import slots
        watched=self.c._read('watched')
        if slots(watched)>=self.c.config.watch_reserve:return None
        after=self.clear_lost(watched)
        if after is None:
            self.c.journal.metric(None,'LOST_TARGET_CLEANUP_UNCONFIRMED')
            # Capacity stays full: repeated unconfirmed cleanup is wedged work.
            report=getattr(self.s,'semantic_report',None)
            if report:report(batch_id=None,state='MAINTENANCE_FAILED',confirmed=0,uncertain=0)
        return after

    def win(self,m,proof):
        t=m['target'];s=self.s
        writes=[(cid,json.loads(body)['operation'],state) for cid,body,state in s.db.execute('SELECT id,body,state FROM c4_work') if json.loads(body)['params'].get('item_id')==t['item_id']]
        for cid,op,state in writes:
            if state!='CONFIRMED':self.reconcile(cid)
        writes=[(cid,op,self.state(cid)) for cid,op,_ in writes]
        writes=[w for w in writes if w[2] is not None]  # refused writes were released
        if any(op=='list' and state=='CONFIRMED' for _,op,state in writes):return True
        pile=self.pile();matches=[r for r in pile['result']['auctions'] if r['item']['item_id']==t['item_id']]
        op='list' if matches else 'move'
        if any(old==op for _,old,_ in writes):return False # Consumed, even if not sent.
        if matches and (len(matches)!=1 or matches[0]['trade_state']!='inactive' or matches[0]['current_bid']!=0):return False
        if not matches and len(pile['result']['auctions'])>=CARD_LIMIT:return False
        moved=confirmed_move(s,t) if op=='list' else None
        win=moved['win'] if moved else self.c._read('watched')
        owned=self.c._read('owned_item',**t) if op=='move' else self.pile()
        rules=self.c.prices.load(key=CardKey(t['definition_id']))
        book=self.book(m,t,proof['paid'],pile)
        flip=m['resale_price']
        if self.c.config.list_markup:
            raised=rules.floor(min(m['resale_price']+self.c.config.list_markup,rules.maximum))
            if raised and raised>flip:flip=raised
        if book=='weekly':
            # Held at +weekly_markup after tax on what we paid, never below the flip price (a
            # card won far under its low); the auction starts one tick below, so it never closes
            # lower (user 2026-12-06: no selling at a loss).
            price=weekly.listing_price(rules,proof['paid'],self.c.config.weekly_markup)
            if price:price=max(price,flip)
            pair=rules.validate_listing(price) if price else None
            if pair is None or pair.status!='LISTABLE':
                self.c.journal.metric(m['batch_id'],'WIN_LISTING_PENDING',target=t,book=book,
                                      reason=pair.reason if pair else 'weekly_price_outside_card_limits');return False
            params=dict(**t,paid=proof['paid'],owned_read_id=owned['command_id'],win_read_id=win['command_id'],
                caps_read_id=rules.caps_read_id,starting_bid=pair.starting_bid,buy_now_price=price,duration=3600)
            cid=self.dispatch(op,params)
            return op=='list' and self.state(cid)=='CONFIRMED'
        # Greatest legal native tick <= resale + markup, within card limits.
        price=flip
        pair=rules.validate_listing(price)
        if pair.status!='LISTABLE':
            self.c.journal.metric(m['batch_id'],'WIN_LISTING_PENDING',target=t,reason=pair.reason);return False
        start=pair.starting_bid
        if self.c.config.list_start=='low':
            # The greatest legal tick <= the card's low, checked against the page (its
            # answers are what dispatch-time authority verifies); else the one-tick start.
            try:
                low=rules.floor(m['resale_price'])
                if low and low<price and low>=rules.minimum and rules.legal(low) and rules.legal(price):start=low
            except (ValueError,TimeoutError):pass
        params=dict(**t,paid=proof['paid'],owned_read_id=owned['command_id'],win_read_id=win['command_id'],
            caps_read_id=rules.caps_read_id,starting_bid=start,buy_now_price=price,duration=3600)
        cid=self.dispatch(op,params)
        return op=='list' and self.state(cid)=='CONFIRMED'

    def book(self,m,t,paid,pile):
        """The card's book, decided once at its first move or listing and kept (c4_books).
        weekly: won during Saturday's buying window while the weekly book, counted from the
        complete transfer-list read (cards not yet moved are not counted), holds at most
        config.weekly_share of free coins plus the cost of every held card."""
        known=book_of(self.s,t['item_id'],paid)
        if known:return known
        book,detail='flip',dict(phase=None)
        if self.c.config.weekly:
            ph=weekly.phase(self.s.now());detail=dict(phase=ph)
            if ph==weekly.WEEKLY_BUY:
                coins=self.c._credits()
                ids={i for i, in self.s.db.execute("SELECT item_id FROM c4_books WHERE book='weekly'")}
                rows=[r for r in pile['result']['auctions'] if r['item']['item_id']!=t['item_id'] and
                      not (r['trade_state']=='closed' and (r.get('current_bid') or 0)>0)]
                held=sum(r['item']['last_sale_price'] for r in rows)
                held_weekly=sum(r['item']['last_sale_price'] for r in rows if r['item']['item_id'] in ids)
                detail.update(coins=coins,held_cost=held,weekly_cost=held_weekly,share=self.c.config.weekly_share)
                if coins is not None and weekly.is_weekly(held_weekly,paid,coins,held,self.c.config.weekly_share):book='weekly'
        with self.s.lock,self.s.db:
            self.s.db.execute('INSERT OR IGNORE INTO c4_books VALUES(?,?,?,?,?,?)',
                              (t['item_id'],book,t['definition_id'],paid,self.s.now().isoformat(),encode(detail)))
        self.c.journal.metric(m['batch_id'],'BOOK',target=t,book=book,paid=paid,**detail)
        return book_of(self.s,t['item_id'],paid)

    def maintenance(self, *, scan=False):
        """One bounded serialized pass, after urgent status/rebid readbacks.

        Sold detection uses the latest complete acquisition/resale observation;
        each relist tick also forces a new inventory. Uncertain target generations
        remain consumed, while disjoint later targets may proceed.
        A slot whose read was unclear (a card just running out reads active with 0 s
        left) and that relisted nothing stays due, so the next pass tries again.
        """
        if not self.s.running():return
        self.recover_bulk()
        mark=self.s.db.execute('SELECT coalesce(max(rowid),0) FROM c4_work').fetchone()[0]
        due=self.s.db.execute('SELECT next_due FROM c4_maintenance').fetchone()[0]
        tick=self.s.now()>=stamp(due)
        if not tick and not scan and self.inventory is None:return
        self.relist_retry=False
        try:
            if tick:
                # Advance before any I/O; interruption cannot reset a tick budget.
                with self.s.lock,self.s.db:self.s.db.execute('UPDATE c4_maintenance SET next_due=?',((self.s.now()+timedelta(seconds=self.c.config.relist_interval)).isoformat(),))
                before=self.pile()
            else:before=self.pile() if scan else self.inventory
            groups=classify(before)
            op='clear_sold' if groups['sold'] else 'relist_all' if tick and groups['expired'] else None
            if not op:return
            if op=='relist_all':
                self.relist(before);return
            confirmed=self.bulk(op)
            if tick and op=='clear_sold' and confirmed:
                after=self.pile();remaining=classify(after)
                if not remaining['sold'] and remaining['expired']:
                    self.relist(after)
        except Exception as error:
            from .controller import error_code
            retry=tick and str(error)=='unproven_native_bulk_semantics' and not self.s.db.execute(
                "SELECT 1 FROM c4_work WHERE rowid>? AND json_extract(body,'$.operation')!='clear_sold'",(mark,)).fetchone()
            self.relist_retry=retry
            if retry:
                with self.s.lock,self.s.db:self.s.db.execute('UPDATE c4_maintenance SET next_due=?',(due,))
            self.c.journal.metric(None,'MAINTENANCE_UNKNOWN',reason='BOUNDED_WORK_UNCONFIRMED',error=error_code(error),retry=retry)

    def bulk(self, op):
        before=self.pile()
        if op=='relist_all':self.release_no_effect(before)
        params=parameters(before,op)
        if not params['expected_item_ids']:return False
        c=self.c.native.envelope(self.c.ids(),op,params);key=action(c,before)
        old=self.s.db.execute('SELECT id,state FROM c4_work WHERE action=?',(key,)).fetchone()
        if old and old[1]!='CONFIRMED' and self.released(old[0]):old=None
        if old:return old[1]=='CONFIRMED' or self.reconcile(old[0])
        cid=self.dispatch(op,params)
        return self.state(cid)=='CONFIRMED'
