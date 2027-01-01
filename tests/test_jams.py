"""Tests for jams.py without a game: a company with one line and trains that stand where the test puts them."""
import json, os, sys, tempfile, unittest
from pathlib import Path

_dir = tempfile.mkdtemp(); os.environ.setdefault('BOT_ENV', os.path.join(_dir, 'none.env'))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'trainbot'))
import config, jams, routes, strategy, upkeep  # noqa: E402

DAY = jams.DAY
QUIET = {'by': [], 'ends': [], 'open': False, 'held': False, 'tiles': 5}


class Game:
    """Answers like the bridge; `sent` are the commands that were really given."""

    def __init__(self):
        self.tick, self.trains, self.rows, self.sent, self.asked, self.refuse, self.extra = 1000 * DAY, {}, {}, [], [], set(), {}
        self.made, self.waiting, self.rating = 100, 0, 80

    def train(self, i, tile, **k):
        self.trains[i] = {'id': i, 'primary': True, 'tile': tile, 'speed': 0, 'loading': False, 'stopped': False, 'in_depot': False, 'to_depot': False, 'crashed': False, 'lost': False,
                          'load': 0, 'room': 60, 'order': 0, 'orders': 3, 'stops': [1, 2], 'last_station': 2, 'engine': 7} | k
        return self

    def wait(self, i, ahead=None, behind=None, **k):
        self.rows[i] = {'id': i, 'stuck': True, 'wait': 99, 'broken': False, 'speed': 0, 'depot': False, 'loading': False, 'tiles': [self.trains[i]['tile']],
                        'ahead': QUIET | (ahead or {}), 'behind': QUIET | (behind or {})} | k
        return self

    def status(self): return {'tick': self.tick, 'in_game': True, 'company': config.COMPANY, 'networking': True, 'server_address': config.SERVER, 'map': [256, 256], 'paused': False, **self.extra}
    def vehicles(self): return [dict(v) for v in self.trains.values()]
    def engines(self): return [{'id': 7, 'speed': 64}]
    def stations(self): return [{'id': 1, 'name': 'Mine', 'tile': [10, 10], 'cargo': [[1, self.waiting, self.rating, 0]]}, {'id': 2, 'name': 'Plant', 'tile': [90, 10], 'cargo': []}]

    def call(self, op, **a):
        if op == 'engines': return {'engines': [{'id': 7, 'speed': 128}, {'id': 8, 'speed': 64}]}
        self.asked.append(op)
        if op == 'traffic': return {'traffic': [self.rows.get(i, {'id': i, 'depot': True, 'broken': False, 'speed': 0}) for i in a['list']]}
        return {'industries': [{'id': 5, 'produces': [[1, self.made]]}]}

    def cmd(self, name, args, test=True):
        if name in self.refuse: return {'ok': False, 'error': 'no'}
        if not test:
            self.sent.append((name, args)); v = self.trains[args['vehicle']]
            if name == 'sell': del self.trains[args['vehicle']]
            if name == 'share_orders': v['stops'] = self.trains[args['from']]['stops']
            if name == 'start_stop': v['stopped'] = not v['stopped']
            if name == 'to_depot': v.update(to_depot=True, loading=False)
            if name == 'skip_to': v['order'] = args['position']
        return {'ok': True, 'cost': 0}


class Post:
    """The part of Builder that jams.py uses."""
    def __init__(self, c): self.c = c
    def _post(self, cmd): return self.c.cmd(cmd['name'], cmd['args'], test=False)
    def _start(self, i): self._post({'name': 'start_stop', 'args': {'vehicle': i}})
    def _wait(self, check): return check()
    def _vehicle(self, i): return self.c.trains.get(i)


class Land:
    """Routes the test decides on: the stations in reach from a depot and for a train that drives about."""
    def __init__(self, depot=(1, 2), drive=(1, 2), near=True): self.depot, self.drive, self.near = set(depot), set(drive), near
    def from_depot(self, tile): return self.depot
    def around(self, tile): return self.drive
    def nearest_depot(self, tiles): return (12, 12) if self.near else None


class Jams(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, strategy, 'renews', strategy.renews); strategy.renews = lambda state: False  # what is sold: test_workless.py
        self.dir = Path(tempfile.mkdtemp()); self.old = config.DATA, config.STOP, jams.crew, jams.repair, jams.w.log, config.SERVER, config.COMPANY
        config.DATA, config.STOP = self.dir, self.dir / 'STOP'; self.said = []; self.fixed = None; config.SERVER, config.COMPANY = '127.0.0.1:1', 1; self.land = Land(); self.addCleanup(setattr, routes, 'look', routes.look); routes.look = lambda c: self.land
        self.addCleanup(setattr, jams, 'HOLD', jams.HOLD)
        jams.crew = Post; jams.repair = lambda c, line, state: self.fixed; jams.w.log = lambda *a: self.said.append(' '.join(map(str, a)))
        self.g = Game(); self.line = {'id': 1, 'state': 'running', 'double': True, 'stations': [1, 2], 'cargo': 1, 'src': 5, 'dst': 6, 'a': 'Mine', 'b': 'Plant'}
        self.state = {'lines': [self.line]}
        (self.dir / 'line_1.json').write_text(json.dumps({'stations': [{'tile': [10, 10], 'length': 4, 'depot': [12, 12]}, {'tile': [90, 10], 'length': 4, 'depot': [88, 12]}], 'stats': {'distance': 80}, 'steps': []}))

    def tearDown(self): config.DATA, config.STOP, jams.crew, jams.repair, jams.w.log, config.SERVER, config.COMPANY = self.old

    def days(self, n, each=None):
        out = []
        for _ in range(0, n, 3):
            if each: each()
            out = jams.step(self.g, self.state); self.g.tick += 3 * DAY
        return out

    def names(self): return [n for n, _ in self.g.sent]

    # -- normal waiting
    def test_nothing_wrong_is_cheap(self):
        self.g.train(1, [30, 10], speed=60).train(2, [10, 10], loading=True); self.assertEqual(self.days(60), []); self.assertEqual(self.g.asked, [])

    def test_red_signal_behind_a_loading_train_is_no_jam(self):
        self.g.train(1, [10, 10], loading=True, last_station=1).train(2, [15, 10]).wait(2, {'by': [1], 'held': True})
        def load(): self.g.trains[1]['load'] = (self.g.trains[1]['load'] + 1) % 60
        self.assertEqual(self.days(200, load), []); self.assertEqual(self.g.sent, [])

    def test_breakdown_is_no_jam(self):
        self.g.train(1, [30, 10]).wait(1, broken=True); self.assertEqual(self.days(60), [])

    def test_waiting_in_the_depot_is_no_dead_end(self):
        self.g.train(1, [12, 12], in_depot=True); self.assertEqual(self.days(100), [])

    def test_paused_game_does_not_count(self):
        self.g.train(1, [30, 10]).wait(1, {}); self.g.extra = {'paused': True}; self.days(200); self.assertEqual(self.g.sent, [])

    def test_one_look_is_not_enough(self):
        self.g.train(1, [30, 10]).wait(1); jams.step(self.g, self.state); self.g.tick += 9 * DAY
        self.assertEqual(jams.step(self.g, self.state), []); self.assertEqual(self.g.sent, [])

    # -- jams
    def test_ring_turns_the_train_with_free_track_behind(self):
        self.g.train(1, [30, 10], load=60).train(2, [34, 10]).wait(1, {'by': [2], 'held': True}).wait(2, {'by': [1], 'held': True}, {'open': True})
        found = self.days(18); self.assertEqual(found[0]['kind'], 'ring'); self.assertEqual(self.g.sent, [('turn', {'vehicle': 2})])
        self.days(60); self.assertEqual(self.names().count('turn'), 1)  # a second turn would undo the first

    def test_no_free_track_behind_means_hands_off(self):
        self.g.train(1, [30, 10]).train(2, [34, 10]).wait(1, {'by': [2], 'held': True}, {'open': True, 'held': True}).wait(2, {'by': [1], 'held': True})
        self.days(60); self.assertEqual(self.g.sent, []); self.assertTrue(any('no more safe steps' in s for s in self.said))

    def test_ring_without_free_track_goes_back_to_a_platform(self):
        """Two farm lines stood still for a year: no signal behind any train was free, but one had its own platform behind it."""
        home = {'ends': [['platform', 10, 10]], 'open': True, 'held': True, 'by': [1]}
        self.g.train(1, [30, 10]).train(2, [34, 10], load=60).wait(1, {'by': [2], 'held': True}, {'ends': [['oneway', 28, 10]]}).wait(2, {'by': [1], 'held': True}, home)
        self.days(18); self.assertEqual(self.g.sent, [('turn', {'vehicle': 2})]); self.days(60); self.assertEqual(self.names().count('turn'), 1)

    def test_no_way_back_to_a_platform_that_others_hold(self):
        self.g.train(1, [30, 10]).train(2, [34, 10]).wait(1, {'by': [2], 'held': True}).wait(2, {'by': [1], 'held': True}, {'ends': [['platform', 10, 10]], 'held': True, 'by': [9]})
        self.days(60); self.assertEqual(self.g.sent, [])

    def test_ring_with_a_way_out_is_no_ring(self):
        self.g.train(1, [30, 10]).train(2, [34, 10]).train(3, [40, 10], speed=50).wait(1, {'by': [2], 'held': True}).wait(2, {'by': [1, 3], 'held': True})
        self.assertEqual(self.days(60), []); self.assertEqual(self.g.sent, [])

    def test_no_red_signal_is_passed_between_passing_places(self):
        v = {1: {'id': 1, 'stops': [7, 8], 'load': 0, 'order': 0, 'orders': 3, 'tile': [30, 10]}}; j = {'kind': 'signal', 'trains': [1], 'root': None}; line = {'id': 1, 'stations': [7, 8], 'double': False}
        names = lambda q: [o[1] for o in jams.options(j, v, {}, {'lines': [q]})]
        self.assertTrue(any('pass_signal' in str(n) for n in names(line))); self.assertFalse(any('pass_signal' in str(n) for n in names(line | {'loops': [[30, 40]]})))

    def test_free_signal_is_passed_only_when_the_client_agrees(self):
        self.g.train(1, [30, 10]).wait(1, {'open': True}); self.days(24); self.assertEqual(self.names(), ['pass_signal'])
        self.g.sent.clear(); self.g.refuse = {'pass_signal'}; self.days(60); self.assertNotIn('pass_signal', self.names())

    def test_track_held_by_somebody_is_never_passed(self):
        self.g.train(1, [30, 10]).wait(1, {'open': True, 'held': True, 'by': [99]}); self.days(100); self.assertEqual(self.g.sent, [])

    def test_stalled_train_leaves_with_what_it_has(self):
        self.g.train(1, [10, 10], loading=True, last_station=1, load=20).train(2, [15, 10]).wait(2, {'by': [1], 'held': True})
        found = self.days(45); self.assertEqual(found[0]['kind'], 'stalled'); self.assertEqual(self.g.sent[0], ('skip_to', {'vehicle': 1, 'position': 2}))

    def test_a_line_that_stalls_again_loses_a_train(self):
        def scene():
            self.g.train(1, [10, 10], loading=True, last_station=1, load=20).train(2, [15, 10]).wait(2, {'by': [1], 'held': True}).train(3, [50, 10], speed=50)
        scene(); self.days(45); self.assertEqual(jams.parked(), set())
        self.g.trains[1].update(loading=False, speed=50); self.g.trains[2]['speed'] = 50; self.days(60); scene(); self.g.sent.clear(); self.days(45)
        self.assertEqual(jams.parked(), {1}); self.assertEqual(self.names()[0], 'to_depot'); self.assertFalse(jams.advice(1)['add_trains'])

    def test_broken_track_is_repaired_once_and_reported_once(self):
        self.g.train(1, [30, 10], speed=50, lost=True).train(2, [60, 10], speed=50, lost=True); self.fixed = '1 missing piece'
        def drive(): self.g.trains[1]['tile'] = [(self.g.trains[1]['tile'][0] + 17) % 99, 10]
        found = self.days(80, drive); self.assertEqual([j['kind'] for j in found], ['broken']); self.assertEqual(self.said.count('jam: 1 missing piece'), 1)
        self.assertEqual(sum('does not find its station' in s for s in self.said), 1)
        self.g.trains[1]['lost'] = self.g.trains[2]['lost'] = False; self.days(40, drive); self.assertTrue(any('flows again' in s for s in self.said))

    # -- lost trains
    def lose(self, days, **k):
        self.g.train(1, [30, 10], speed=50, lost=True, age=100, max_age=5000, **k)
        def drive(): self.g.trains[1]['tile'] = [(self.g.trains[1]['tile'][0] + 17) % 99, 10]
        return self.days(days, drive)

    def test_lost_train_goes_to_the_station_it_can_reach(self):
        self.land.drive = {2, 9}; self.lose(45); self.assertEqual(self.g.sent, [('skip_to', {'vehicle': 1, 'position': 2})])

    def test_train_that_stays_lost_goes_to_a_depot_and_drives_on_when_there_is_a_way(self):
        self.land.drive = {9}; self.lose(48); self.assertEqual(self.g.sent, []); self.days(24); self.assertEqual(self.names(), ['to_depot']); self.assertEqual(jams.parked(), {1})
        self.g.trains[1].update(stopped=True, in_depot=True, to_depot=False, lost=False); self.land.depot = {9}; self.days(300)
        self.assertEqual(self.names(), ['to_depot']); self.assertEqual(sum('cannot reach any station' in s for s in self.said), 1)
        self.land.depot = {2}; self.days(60); self.assertEqual(self.names(), ['to_depot', 'skip_to', 'start_stop']); self.assertEqual(self.g.trains[1]['order'], 2)

    def test_worn_out_lost_train_waits_in_the_depot_for_its_sale(self):
        self.land.drive = set(); self.lose(75); self.g.trains[1].update(stopped=True, in_depot=True, to_depot=False, lost=False, age=5001); self.days(100); self.assertEqual(self.names(), ['to_depot']); self.assertEqual(jams.parked(), {1})

    def test_lost_train_without_any_way_is_reported_once_a_year(self):
        self.land.drive = set(); self.g.refuse = {'to_depot'}; self.lose(400); self.assertEqual(self.g.sent, []); self.assertEqual(sum('Somebody has to look' in s for s in self.said), 1)
        self.lose(200); self.assertEqual(sum('Somebody has to look' in s for s in self.said), 2)

    def test_resting_train_is_not_started_where_it_cannot_go_on(self):
        import renewal; self.addCleanup(setattr, renewal, 'STATE', renewal.STATE); renewal.STATE = self.dir / 'renewal.json'
        self.g.train(1, [12, 12], stopped=True, in_depot=True); self.days(3); m = jams.load(); m['parked'] = {'1': {'line': 1, 'since': 0, 'order': None, 'stops': [1, 2], 'ids': [1], 'why': 'slow'}}; jams.save(m)
        renewal.STATE.write_text(json.dumps({'jobs': [{'lines': [1]}]})); self.land.depot = {9}; self.days(60); self.assertEqual(self.g.sent, []); self.assertEqual(jams.parked(), {1})
        self.land.depot = {2}; self.days(60); self.assertEqual(self.names(), ['skip_to', 'start_stop'])

    def test_no_train_goes_to_the_depot_of_another_line(self):
        self.g.train(1, [30, 10], last_station=2); self.land.depot = {2}; self.assertFalse(routes.fit(self.g, self.g.trains[1])); self.land.depot = {1}; self.assertTrue(routes.fit(self.g, self.g.trains[1]))
        self.land.depot = {2}; self.g.train(1, [10, 10], loading=True, last_station=1); self.assertTrue(routes.fit(self.g, self.g.trains[1]))  # it is at 1 already
        self.land.near = False; self.assertFalse(routes.fit(self.g, self.g.trains[1]))

    def test_repair_looks_at_the_main_line_too(self):
        main = {'id': 3, 'stations': [7, 2]}; branch = {'id': 1, 'stations': [1, 2], 'main': '7-2'}; self.assertEqual([q['id'] for q in jams.whole([1], {'lines': [main, branch, {'id': 4, 'stations': [5, 6]}]})], [1, 3])

    def test_moving_queue_is_no_signal_jam(self):
        self.g.train(1, [30, 10])
        def flick(): n = self.g.tick // DAY // 3 % 3; self.g.wait(1, {'open': True, 'held': n == 0, 'by': [9] if n == 0 else []})
        self.assertEqual(self.days(100, flick), []); self.assertEqual(self.g.sent, [])

    def test_stopped_train_in_the_way_is_started_once(self):
        self.g.train(1, [30, 10], stopped=True).train(2, [26, 10]).wait(2, {'by': [1], 'held': True})
        self.assertEqual(self.days(18)[0]['kind'], 'stopped'); self.assertEqual(self.names(), ['start_stop'])
        self.g.trains[2]['speed'] = 50; self.days(60); self.g.trains[2]['speed'] = 0; self.g.trains[1]['stopped'] = True; self.days(100)
        self.assertEqual(self.names(), ['start_stop'])  # a player who stops it again means it

    def test_stopped_train_in_a_station_is_started_and_the_queue_behind_it_is_not_blamed(self):
        self.g.train(1, [90, 10], stopped=True, loading=True, last_station=2, order=2)
        for i in (2, 3, 4): self.g.train(i, [80 - i, 10], load=60, order=2, last_station=1).wait(i, {'by': [1], 'held': True})
        kinds = set()
        def flow():
            kinds.update(j['kind'] for j in jams.load().get('jams', []))
            if not self.g.trains[1]['stopped']: [self.g.trains[i].update(speed=50) for i in (2, 3, 4)]
        self.days(100, flow); self.assertEqual(kinds, {'stopped'}); self.assertEqual(self.g.sent, [('start_stop', {'vehicle': 1})]); self.assertTrue(jams.advice(1)['add_trains'])

    def test_stopped_train_on_one_of_two_platforms(self):
        self.g.train(1, [90, 10], stopped=True, loading=True, last_station=2, order=2)
        for i in (2, 3, 4): self.g.train(i, [80 - i, 10], load=60, order=2, last_station=1)
        def creep():
            for i in (2, 3, 4): self.g.trains[i]['tile'] = [60 + self.g.tick // DAY % 20 - i, 10]
        self.days(60, creep); self.assertEqual(self.g.sent, [('start_stop', {'vehicle': 1})])

    def test_train_that_cannot_find_its_depot_skips_the_check_up(self):
        self.g.train(1, [30, 10], speed=50, lost=True, order=1, load=60); self.days(18); self.assertEqual(self.g.sent, [('skip_to', {'vehicle': 1, 'position': 2})])


    def test_foreign_or_unknown_trains_are_only_reported(self):
        for i in (1, 2): self.g.train(i, [30 + i, 10], stops=[8, 9])
        self.g.wait(1, {'by': [2], 'held': True}, {'open': True}).wait(2, {'by': [1], 'held': True}, {'open': True}); self.days(60); self.assertEqual(self.g.sent, [])
        self.assertTrue(any('not one of my lines' in s for s in self.said))

    # -- too many trains
    def crowd(self, n):
        self.g.train(1, [10, 10], loading=True, last_station=1).train(2, [11, 10], loading=True, last_station=1)
        for i in range(3, n + 1): self.g.train(i, [12, 12], in_depot=True)

    def test_only_as_many_trains_run_as_the_cargo_supports(self):
        self.crowd(12); keep = jams.supported(self.g, self.line, {v['id']: v for v in self.g.vehicles()}); self.assertTrue(2 <= keep < 9)
        found = self.days(60); running = [v for v in self.g.trains.values() if not v['stopped']]; self.assertEqual(len(running), keep); self.assertEqual(set(self.names()), {'start_stop'})
        self.assertIn(1, found[0]['lines']); a = jams.advice(1); self.assertFalse(a['add_trains']); self.assertEqual(len(a['spare']), 12 - keep)
        self.assertEqual(len(jams.parked()), 12 - keep)  # and upkeep.py leaves them alone

    def test_resting_trains_return_when_there_is_more_cargo(self):
        self.crowd(12); self.days(60); parked = len(jams.parked()); self.g.made, self.g.waiting = 400, 300
        for v in self.g.trains.values():
            if not v['stopped']: v['speed'] = 50
        self.days(400); self.assertLess(len(jams.parked()), parked)

    def test_single_track_takes_two_trains(self):
        self.line['double'] = False; self.crowd(7); self.days(60); self.assertEqual(sum(not v['stopped'] for v in self.g.trains.values()), 2)

    def test_full_end_station_slows_every_line_that_ends_there(self):
        self.state['lines'] += [self.line | {'id': n, 'stations': [n + 10, 2], 'a': f'Mine {n}'} for n in (2, 3)]
        for n in (2, 3): (self.dir / f'line_{n}.json').write_text((self.dir / 'line_1.json').read_text())
        stops = {1: [1, 2], 2: [12, 2], 3: [13, 2]}
        for i in range(1, 13): self.g.train(i, [60 + i, 10], load=60, order=2, stops=stops[i % 3 + 1], last_station=stops[i % 3 + 1][0]).wait(i, {'by': [50], 'held': True})
        self.g.train(50, [90, 10], loading=True, last_station=2, stops=[1, 2], order=2)
        def unload(): self.g.trains[50]['load'] = (self.g.trains[50]['load'] + 7) % 60
        found = self.days(60, unload); j = found[0]; self.assertEqual((j['kind'], j['lines'], j['place']), ('station', [1, 2, 3], 'Plant'))
        self.assertEqual({jams.advice(n)['add_trains'] for n in (1, 2, 3)}, {False}); self.assertEqual(self.g.sent, [])  # nobody with cargo is stopped on the way

    def test_trains_that_wait_for_a_load_are_no_busy_junction(self):
        self.g.train(1, [10, 10], loading=True, last_station=1, load=5).train(9, [30, 10], speed=0, order=2, load=60)
        for i in (2, 3, 4): self.g.train(i, [14 + 4 * i, 10]).wait(i, {'by': [9], 'held': True})
        def move(): self.g.trains[9]['tile'] = [30 + self.g.tick % 7, 10]; self.g.trains[1]['load'] = (self.g.trains[1]['load'] + 1) % 60
        self.assertFalse(any(j.get('kind') == 'junction' for j in self.days(150, move))); self.assertFalse(any('near Mine cannot take' in s for s in self.said))
        for i in (2, 3, 4): self.g.trains[i].update(load=60, order=2)
        self.days(150, move); self.assertTrue(any('near Mine cannot take' in s for s in self.said))

    def test_a_train_in_a_depot_is_in_nobodys_way(self):
        self.g.train(9, [30, 10], stopped=True, in_depot=True).train(1, [30, 10]).wait(1, {'by': [9], 'held': True}); self.days(60); self.assertFalse(any('stopped train' in s for s in self.said))

    def test_junction_names_the_lines(self):
        s = {'lines': [self.line, self.line | {'id': 2, 'a': 'Pit', 'stations': [3, 2]}]}
        self.assertEqual(jams.place(s, self.g.stations(), [1, 2], [50, 10]), 'the junction of Mine - Plant and Pit - Plant')

    def test_repair_keeps_away_from_a_rebuilt_station(self):
        step = lambda x: {'name': 'station', 'args': {'tile': [x, 10], 'platforms': 2, 'length': 4}}; site = {'platforms': 2, 'length': 4}
        plan = {'steps': [step(10), step(90)], 'stations': [site | {'tile': [10, 10]}, site | {'tile': [90, 10]}]}; self.assertEqual(jams.rebuilt(plan), set())
        plan['stations'][1]['platforms'] = 4; self.assertEqual(jams.rebuilt(plan), {(90, 10)})
        (self.dir / 'stations.json').write_text(json.dumps({'1': {'job': {'before': site | {'tile': [10, 10]}, 'after': site}}})); self.assertEqual(jams.rebuilt(plan), {(10, 10), (90, 10)})

    # -- spacing
    def test_a_bunch_is_left_alone_and_who_was_held_back_drives_on(self):
        for i in range(1, 13): self.g.train(i, [70 - 2 * i, 10], speed=20 + i)
        self.g.waiting = 395; self.assertEqual(self.days(60), []); self.assertEqual(self.g.sent, [])
        self.g.trains[3].update(stopped=True, in_depot=True, order=1, tile=[12, 12]); m = jams.load(); m['held'] = {'3': {'line': 1, 'since': 0}}; m['spacing']['1']['on'] = 1; jams.save(m)
        self.days(20); self.assertFalse(self.g.trains[3]['stopped']); self.assertEqual(jams.load()['held'], {})

    def test_bunch_is_seen_although_nobody_stands_still(self):
        jams.HOLD = True
        for i in range(1, 13): self.g.train(i, [70 - 2 * i, 10], speed=20 + i)
        self.days(12); self.g.waiting = 395; found = self.days(27); self.assertEqual(found[0]['lines'], [1]); self.assertFalse(jams.advice(1)['add_trains']); self.assertTrue(any('one bunch' in s for s in self.said))
        # They load and leave: the first goes, the next ones wait in the depot, each starts a while after the one before.
        starts = []
        for i in range(1, 5): self.g.trains[i].update(tile=[12, 12], order=1, load=60, last_station=1)
        for _ in range(60):
            jams.step(self.g, self.state); self.g.tick += DAY
            for i in range(1, 5):
                v = self.g.trains[i]
                if v['to_depot']: v.update(to_depot=False, in_depot=True, stopped=True, speed=0)
                if v['stopped'] is False and v['in_depot']: v.update(in_depot=False, order=2, tile=[60, 10], speed=90); starts.append(self.g.tick // DAY)
        self.assertEqual(self.names().count('to_depot'), 3); self.assertEqual(len(starts), 3); self.assertGreaterEqual(min(b - a for a, b in zip(starts, starts[1:])), 4); self.assertEqual(jams.load()['held'], {})

    def test_holding_trains_back_never_makes_the_round_longer(self):
        plan = json.loads((self.dir / 'line_1.json').read_text(encoding='utf-8')); straight = jams.trip(self.line, [80]); plan['stats']['distance'] = 300
        plan['mainline'] = {'lanes': {'out': [[0, 0, 0, 1, 0]] * 400}}; plan['stations'] = [{'length': 5, 'depot': [13, 10]}] * 2; (self.dir / 'line_1.json').write_text(json.dumps(plan))
        self.assertAlmostEqual(jams.way(plan), 217); self.assertGreater(jams.trip(self.line, [80]), straight)  # 400 diagonal pieces are 200 tiles
        for i in range(1, 5): self.g.train(i, [12, 12], order=1, load=60, last_station=1)
        for i in range(1, 5): self.g.trains[i].update(stopped=True, in_depot=True)
        m = {'spacing': {'1': {'on': 1, 'last': 0, 'seen': [], 'slow': {}}}, 'speeds': {'7': 80}, 'held': {str(i): {'line': 1, 'since': i} for i in range(1, 5)}}; starts = []
        for day in range(400, 700):
            V = {v['id']: v for v in self.g.vehicles()}; n = self.names().count('start_stop'); jams.gaps(self.g, m, V, self.state, day * DAY)
            if self.names().count('start_stop') > n: starts.append(day)
        drive = 2 * 217 / (.036 * 80 * .9) + 8; self.assertEqual(len(starts), 4); self.assertLessEqual(4 * (starts[1] - starts[0]), drive + 4)

    def test_spread_trains_or_no_cargo_are_no_bunch(self):
        for i in range(1, 13): self.g.train(i, [10 + 12 * (i % 6), 10], order=2 * (i > 6), speed=60)
        self.g.waiting = 395; self.assertEqual(self.days(60), [])
        for i in range(1, 13): self.g.train(i, [70 - 2 * i, 10], speed=60)
        self.g.waiting = 20; self.assertEqual(self.days(60), []); self.assertEqual(self.g.sent, [])

    def test_a_bunch_at_a_small_source_but_not_on_a_single_line(self):
        jams.HOLD = True
        [self.g.train(i, [70 - 2 * i, 10], speed=60) for i in range(1, 6)]; self.g.waiting = 40; self.line.update(double=False, loops=[[30, 40]])
        self.days(60); self.assertFalse(jams.load().get("spacing", {}).get("1", {}).get("on"))  # there trains wait for each other: holding one back helps nobody
        self.line.update(double=True); self.days(60); self.assertTrue(jams.load()["spacing"]["1"]["on"])

    def test_a_train_that_loads_at_a_small_source_is_no_bunch(self):
        for i in range(1, 6): self.g.train(i, [70 - 2 * i, 10], speed=60)
        self.g.train(6, [10, 10], loading=True, last_station=1); self.g.waiting = 40; self.days(60); self.assertFalse(jams.load()["spacing"]["1"]["on"])

    def test_trains_whose_cargo_nobody_takes_rest_until_somebody_does(self):
        self.line.update(trouble='Plant does not accept it any more'); self.g.train(1, [30, 10], speed=60).train(2, [60, 10], speed=60)
        self.days(60); self.assertEqual(self.g.sent, [])  # that may still be helped
        self.line['refused'] = True; self.days(60); self.assertEqual(self.names(), ['to_depot'] * 2)
        for v in self.g.trains.values(): v.update(to_depot=False, in_depot=True, stopped=True, tile=[88, 12], speed=0)
        self.days(300); self.assertEqual(len(self.g.sent), 2); self.assertEqual(jams.parked(), {1, 2}); self.g.made = 5000
        self.line.update(trouble=''); del self.line['refused']; self.days(300); self.assertIn('start_stop', self.names())

    def test_a_line_that_is_being_moved_is_left_alone(self):
        self.line['state'] = 'moving'; self.g.train(1, [30, 10]).wait(1); self.days(200); self.assertEqual(self.g.sent, [])

    def test_resting_trains_return_when_cargo_piles_up(self):
        self.crowd(12); self.days(60); parked = len(jams.parked()); self.assertGreater(parked, 3); self.g.waiting = 600
        def drive():
            for v in self.g.trains.values(): v['speed'] = 0 if v['stopped'] else 50
        self.days(200, drive); self.assertLess(len(jams.parked()), parked - 2)

    def test_a_train_that_was_just_sent_to_rest_is_not_sent_twice(self):
        self.crowd(12); real = self.g.cmd
        def cmd(name, a, test=True):
            if name == 'to_depot' and not test: self.assertNotIn(a['vehicle'], sent); sent.append(a['vehicle'])
            return real(name, a, test)
        sent = []; self.g.cmd = cmd; self.days(200); gone = [i for i, v in self.g.trains.items() if v['stopped'] or v.get('to_depot')]
        self.assertTrue(gone); self.assertLessEqual(set(gone), jams.parked())

    def test_a_train_half_out_of_its_depot_is_not_put_to_rest(self):
        self.crowd(12); self.g.trains[12]['in_depot'] = False; self.days(60)
        self.assertFalse(self.g.trains[12]['stopped']); self.assertNotIn(12, jams.parked()); self.assertGreater(len(jams.parked()), 3)
        i = min(jams.parked()); self.g.trains[i]['in_depot'] = False; self.days(6)  # one that an older version left like that
        self.assertFalse(self.g.trains[i]['stopped']); self.assertNotIn(i, jams.parked())

    def test_a_factory_is_judged_by_its_year(self):
        (config.DATA / 'made.json').write_text(json.dumps({'5 1': [300] * 12})); self.g.made = 0; old = self.g.call
        self.g.call = lambda op, **a: {'industries': [{'id': 5, 'produces': [[1, 0]], 'turns': [[2, 1, 256]]}]} if op == 'industries' else old(op, **a)
        self.crowd(12); V = {v['id']: v for v in self.g.vehicles()}; self.assertGreater(jams.supported(self.g, self.line, V), 5)

    def test_slow_engine_rests_when_it_is_empty(self):
        self.g.train(1, [30, 10], speed=64, engine=8, order=2, load=60)
        for i in range(2, 6): self.g.train(i, [30 - 2 * i, 10], speed=60, order=2, load=60)
        self.days(40); self.assertEqual(self.g.sent, [])
        for i in range(1, 6): self.g.trains[i].update(order=0, load=0, tile=[40 + 2 * i, 10])
        self.days(9); self.assertEqual(self.g.sent, [('to_depot', {'vehicle': 1})]); self.g.trains[1].update(stopped=True, in_depot=True, to_depot=False); self.days(400)
        self.assertEqual(self.g.sent, [('to_depot', {'vehicle': 1})]); self.assertTrue(jams.advice(1)['add_trains']); self.assertEqual(jams.parked(), {1})

    # -- together with renewal.py
    def renamed(self, i, n): self.g.trains[n] = self.g.trains.pop(i) | {'id': n}

    def test_a_resting_train_that_the_game_renews_is_not_forgotten(self):
        self.crowd(12); self.days(60); rest = sorted(jams.parked())
        for k, i in enumerate(rest): self.renamed(i, 900 + k)
        self.g.train(950, [12, 12], in_depot=True, stopped=True, stops=[3, 4]); self.days(3); self.assertEqual(jams.parked(), {900 + k for k in range(len(rest))}); self.g.trains.pop(950)
        self.g.made, self.g.waiting = 400, 300
        for v in self.g.trains.values():
            if not v['stopped']: v['speed'] = 50
        self.days(400); self.assertLess(len(jams.parked()), len(rest)); self.assertTrue(any(i >= 900 and not v['stopped'] for i, v in self.g.trains.items()))

    def test_two_records_never_take_the_same_train(self):
        self.g.train(9, [12, 12], in_depot=True, stopped=True); r = {'line': 1, 'since': 0, 'order': None, 'stops': [1, 2], 'ids': [1, 2]}; m = {'parked': {'1': dict(r)}, 'held': {'2': dict(r)}}
        jams.follow(m, {9: self.g.trains[9]}); self.assertEqual((list(m['parked']), list(m['held'])), (['9'], ['2']))
        import renewal; self.addCleanup(setattr, renewal, 'STATE', renewal.STATE); renewal.STATE = self.dir / 'renewal.json'
        (self.dir / 'renewal.json').write_text(json.dumps({'sent': {'9': {}}})); m = {'parked': {'1': dict(r)}}; jams.follow(m, {9: self.g.trains[9]}); self.assertEqual(list(m['parked']), ['1'])

    def test_no_train_is_put_aside_while_its_line_is_renewed(self):
        import renewal; self.addCleanup(setattr, renewal, 'STATE', renewal.STATE); renewal.STATE = self.dir / 'renewal.json'
        (self.dir / 'renewal.json').write_text(json.dumps({'jobs': [{'lines': [1]}]})); self.crowd(12); self.days(60); self.assertEqual(jams.parked(), set())
        (self.dir / 'renewal.json').write_text('{}'); self.days(60); self.assertTrue(jams.parked())

    # -- the frame
    def test_stop_file_and_wrong_game(self):
        self.g.train(1, [30, 10]).train(2, [34, 10]).wait(1, {'by': [2], 'held': True}).wait(2, {'by': [1], 'held': True}, {'open': True})
        config.STOP.write_text(''); self.days(60); config.STOP.unlink()
        for wrong in ({'company': 9}, {'server_address': '127.0.0.1:2'}, {'in_game': False}): self.g.extra = wrong; self.days(60)
        self.assertEqual(self.g.sent, [])

    def test_second_time_at_the_same_place_asks_for_a_lasting_fix(self):
        m = {'tick': 1000 * DAY, 'jams': [{'lines': [1], 'kind': 'junction', 'place': 'x', 'count': 2, 'cleared': False, 'last': 1000 * DAY}]}
        a = jams.advice(1, m, self.line); self.assertEqual((a['add_trains'], a['fix'], a['priority']), (False, 'waiting track', 3)); self.assertTrue(jams.advice(2, m)['add_trains'])

    def test_older_save_starts_afresh(self):
        self.g.train(1, [30, 10], speed=5); self.days(30); self.g.tick = 10 * DAY; self.assertEqual(self.days(9), []); self.assertEqual(jams.load()['tick'], 16 * DAY)


if __name__ == '__main__': unittest.main()
