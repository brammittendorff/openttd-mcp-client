"""The train bot. Lines wait in data/queue.json.

  bot.cmd status                       is the bot in the right game and company?
  bot.cmd towns                        largest towns, to choose from
  bot.cmd add "Town A" "Town B" [n]    queue a line with n trains (default 6)
  bot.cmd run                          plan and price the queue, build nothing
  bot.cmd run --build                  build for real, spending company money
  bot.cmd play                         look where the world is at and say what the bot would do; changes nothing
  bot.cmd play --build [--once]        new company: take the maximum loan, build the best lines, then watch and repay (see strategy.py)
  bot.cmd upkeep                       report trains that stand still, are lost, crashed or earn very little
  bot.cmd upkeep --fix                 also start trains that were left standing
  bot.cmd watch                        keep the bot in the game: restart it when needed
  bot.cmd watch --again                the same, after it gave up (kicked, wrong password, ...)
"""
import json, sys, time
import config, link, lines, planner, strategy, upkeep, watch, world
import lines_base as w
from bridge_client import BridgeClient, BridgeError
from builder import Halt


def connect():
    if not config.SERVER: sys.exit('Set OTTD_SERVER in .env first (copy .env.example).')
    if not config.TOKEN_FILE.exists(): sys.exit('The bot is not started yet: run start' + config.CMD + ' first.')
    c = BridgeClient(port=config.PORT, token_file=config.TOKEN_FILE)
    try: return c, right_place(c.status())
    except BaseException: c.close(); raise  # the client answers one connection at a time, so never leave one behind


def right_place(s):
    if not s.get('in_game'): sys.exit('The bot is not in a game yet. Check the server, the password and data/client.log.')
    if s.get('server_address') != config.SERVER: sys.exit(f"Connected to {s.get('server_address')}, but .env says {config.SERVER}.")
    if s['company'] != config.COMPANY:
        sys.exit(f"The bot is on the server, but not in company {config.COMPANY + 1}. Someone in that company can allow it in the list of players,\n"
                 f"or the server host can type:  authorized_key add company:{config.COMPANY + 1} {s.get('public_key')}\nThen restart the bot.")
    return s


def add(c, a, b, trains):
    towns = {t['name']: t['tile'] for t in c.call('towns')['towns']}
    if missing := [n for n in (a, b) if n not in towns]: sys.exit(f'No such town: {missing}')
    def put(q):
        n = max((j['id'] for j in q), default=0) + 1
        q.append({'id': n, 'a': a, 'b': b, 'a_xy': towns[a], 'b_xy': towns[b], 'trains': trains, 'railtype': config.RAILTYPE, 'state': 'todo'}); return n
    print('queued as line', w.update(put))


def run(c, build):
    if not build:
        for j in [j for j in json.load(open(w.H / 'queue.json')) if j['state'] == 'todo']: w.log(j['a'], '-', j['b'], lines.line(c, j, dry_run=True)[0])
        return
    def lost(q):  # left by a bot that was killed halfway: never silently built again
        for j in q:
            if j['state'] == 'building': j['state'] = 'interrupted'; w.log('interrupted earlier, check it in the game:', j['a'], '-', j['b'])
    w.update(lost); fails = 0; c.patience = 600  # nobody comes back later to go on with a line from the queue
    while fails < 3 and not config.STOP.exists():
        def take(q):
            for j in q:
                if j['state'] == 'todo': j['state'] = 'building'; return dict(j)
        j = w.update(take)
        if not j: break
        t = time.time()
        if sum(v['primary'] for v in c.vehicles()) + j['trains'] > config.MAX_TRAINS: st, spent = 'no train slots left', 0
        else:
            try: st, spent = lines.line(c, j, dry_run=False)
            except planner.PlanError as e: st, spent = f'no route: {e}', 0
            except Exception as e: st, spent = f'{type(e).__name__}: {e}'[:300], None
        def put(q):
            for x in q:
                if x['id'] == j['id']: x.update(state=st, spent=spent, seconds=round(time.time() - t))
        w.update(put); w.log('==', j['a'], '-', j['b'], st, 'spent', spent)
        if st in ('uncertain', 'refused', 'stopped', 'slow') or spent is None: break
        fails = 0 if st == 'done' else fails + 1
    w.log('finished')


def main(a):
    c, s = connect()
    if a[0] == 'status': print(json.dumps(s, indent=1))
    elif a[0] == 'towns':
        for t in sorted(c.call('towns')['towns'], key=lambda t: -t['population'])[:30]: print(f"{t['population']:>8}  {t['name']}  {t['tile']}")
    elif a[0] == 'add': world.fill_settings(c); add(c, a[1], a[2], int(a[3]) if len(a) > 3 else 6)
    elif a[0] == 'upkeep':
        if '--fix' in a and config.STOP.exists(): sys.exit('data/STOP exists: nothing is changed.')
        upkeep.show(upkeep.run(c, '--fix' in a), c.vehicles())
    else: world.fill_settings(c); run(c, '--build' in a)


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'): sys.stdout.reconfigure(encoding='utf-8')
    a = sys.argv[1:]
    if not a or a[0] not in ('status', 'towns', 'add', 'run', 'upkeep', 'watch', 'play') or (a[0] == 'add' and len(a) < 3): sys.exit(__doc__.replace('bot.cmd', 'bot' + config.CMD))
    config.DATA.mkdir(exist_ok=True)
    if not config.WINDOWS: strategy.print = lambda *x, **k: print(*(str(t).replace('bot.cmd', 'bot.sh') for t in x), **k)   # its texts name the Windows command
    if a[0] == 'watch': sys.exit(watch.main('--again' in a))
    if watch.STOPPED.exists(): print('The keeper gave up earlier:', watch.STOPPED.read_text(encoding='utf-8'), file=sys.stderr)
    if not (w.H / 'queue.json').exists(): (w.H / 'queue.json').write_text('[]')
    try:
        if a[0] == 'play': sys.exit(strategy.play(connect, '--build' in a, '--once' in a, rejoin=watch.Rejoin(strategy.w.log)))
        with link.Lock(config.DATA / 'link.lock', wait=30): main(a)
    except link.Busy: sys.exit('Another bot command is using the link. Try again when it is finished.')
    except Halt as h: sys.exit(f'Halted: {h.reason}')
    except BridgeError as e: sys.exit(f'Link to the bot failed: {e}')
