"""Tests for workless.py: what happens to trains that rest in a depot, and whether trains wait already where one more would be bought."""
import json, unittest

import test_jams as base
from test_jams import DAY
import config, jams, strategy, workless


class Workless(base.Jams):
    """Two lines with the same cargo; line 1 is the one of test_jams.py."""

    def setUp(self):
        super().setUp(); self.addCleanup(setattr, strategy, 'renews', strategy.renews); strategy.renews = lambda s: self.sells; self.sells = True
        self.addCleanup(setattr, strategy, 'STATE', strategy.STATE); strategy.STATE = self.dir / 'play.json'; self.land.depot = {1, 2, 3, 4}
        self.addCleanup(setattr, config, 'DATA', config.DATA)

    def other(self, **k):
        q = {'id': 2, 'state': 'running', 'double': True, 'stations': [3, 4], 'cargo': 1, 'src': 7, 'dst': 8, 'a': 'Pit', 'b': 'Works'} | k; self.state['lines'].append(q)
        (self.dir / 'line_2.json').write_text((self.dir / 'line_1.json').read_text()); self.g.train(20, [50, 50], speed=60, stops=[3, 4], units=[[7, 1, 0], [9, 1, 60]], length=48); return q

    def rest(self, i, days=0, why='queue', line=1, **k):
        self.g.train(i, [12, 12], **{'stopped': True, 'in_depot': True, 'units': [[7, 1, 0], [9, 1, 60]], 'length': 48, 'value': 5000} | k); m = jams.load() or jams.memory(self.g.status())
        m['parked'][str(i)] = {'line': line, 'since': self.g.tick - days * DAY, 'order': None, 'stops': self.g.trains[i]['stops'], 'ids': [i], 'why': why}; jams.save(m)

    def goods(self, **rows):
        """Rating and heap per station: s1=(80, 0)."""
        self.g.stations = lambda: [{'id': i, 'name': f'S{i}', 'tile': [10 * i, 10], 'cargo': [[1, h, r, 0]]} for i, (r, h) in ((int(k[1:]), v) for k, v in rows.items())]

    # -- back to work
    def test_it_goes_back_when_cargo_waits(self):
        self.g.train(1, [40, 10], speed=60); self.rest(5, 20); self.goods(s1=(80, 70)); self.days(6); self.assertEqual(self.names(), ['start_stop']); self.assertEqual(jams.parked(), set())

    def test_a_line_whose_station_shows_no_cargo_needs_no_train(self):
        import jams
        from unittest import mock
        with mock.patch.object(workless, 'goods', lambda q, stations: []), mock.patch.object(workless, 'short', lambda *a: '9 waiting'), mock.patch.object(workless, 'mean', lambda *a: None), mock.patch.object(workless, 'low', lambda *a: False), \
             mock.patch.object(jams, 'crew_of', lambda q, V: []), mock.patch.object(jams, 'supported', lambda *a: 0):
            self.assertEqual(workless.wants(None, {'id': 1, 'double': True}, {'jams': [], 'parked': {}}, {}, [], 10 ** 8), '9 waiting')

    def test_it_goes_back_when_nobody_loads_and_the_rating_is_low(self):
        self.g.train(1, [40, 10], speed=60); self.rest(5, 20); self.goods(s1=(60, 0)); self.days(6); self.assertEqual(self.names(), ['start_stop'])

    def test_the_next_one_goes_after_a_round_trip(self):
        self.g.train(1, [40, 10], speed=60); self.rest(5, 20); self.rest(6, 20); self.goods(s1=(60, 70)); jams.trip, old = lambda q, fast: 60, jams.trip; self.addCleanup(setattr, jams, 'trip', old)
        self.days(50); self.assertEqual(self.names(), ['start_stop']); self.days(20); self.assertEqual(self.names(), ['start_stop'] * 2)

    def test_not_while_others_wait_for_a_load(self):
        self.g.train(1, [10, 10], loading=True, last_station=1).train(2, [11, 10]).train(3, [12, 10]); self.rest(5, 20); self.goods(s1=(60, 0)); self.days(30); self.assertNotIn(('start_stop', {'vehicle': 5}), self.g.sent)

    def test_a_single_track_never_gets_more_than_can_pass(self):
        self.line['double'] = False; self.g.train(1, [40, 10], speed=60).train(2, [60, 10], speed=60); self.rest(5, 20); self.goods(s1=(40, 900)); self.days(60); self.assertEqual(self.g.sent, [])

    def test_not_sold_while_the_rating_is_low_on_average(self):
        self.g.train(1, [40, 10], speed=60).train(2, [60, 10], speed=60); self.rest(5, 20)
        for k in range(60): self.goods(s1=(0, 90 if k % 5 == 0 else 60)); self.days(3); self.assertNotIn('sell', self.names())

    # -- another line
    def test_it_moves_to_a_line_that_needs_it(self):
        self.other(); self.g.train(1, [10, 10], loading=True, last_station=1); self.rest(5, 40); self.goods(s1=(80, 0), s3=(50, 200)); self.days(6)
        self.assertEqual(self.names(), ['share_orders', 'start_stop']); self.assertEqual(self.g.trains[5]['stops'], [3, 4]); self.assertEqual(jams.parked(), set())

    def test_not_to_a_line_where_it_cannot_work(self):
        self.g.train(1, [10, 10], loading=True, last_station=1); self.goods(s1=(80, 0), s3=(50, 200)); q = self.other(); f = self.dir / 'line_2.json'; whole = f.read_text(); plan = json.loads(whole)
        def tried(**k): self.g.sent.clear(); self.rest(5, 40, **k); self.days(3); return self.names()
        self.assertEqual(tried(units=[[7, 5, 0], [9, 5, 60]]), [])  # another cargo
        self.assertEqual(tried(length=64), []); self.assertEqual(tried(engine=8), [])  # longer, or slower, than what drives there
        self.land.depot = {1, 2, 3}; self.assertEqual(tried(), []); self.land.depot = {1, 2, 3, 4}
        f.write_text(json.dumps(plan | {'railtype': 3})); self.assertEqual(tried(), []); f.write_text(whole)
        q['trouble'] = 'closed'; self.assertEqual(tried(), []); del q['trouble']; self.assertEqual(tried(), ['share_orders', 'start_stop'])

    # -- nobody takes the cargo any more
    def shut(self, ago):
        self.line.update(trouble='Town does not accept it any more', refused=True, shut=self.g.tick - ago * DAY)

    def test_trains_of_a_line_without_a_taker_wait_a_year_and_then_work_elsewhere(self):
        self.other(); self.goods(s1=(80, 0), s3=(50, 200)); self.shut(200); self.rest(5, 150, 'no taker'); self.days(150); self.assertEqual(self.names(), []); self.days(40)
        self.assertEqual(self.names(), ['share_orders', 'start_stop']); self.assertEqual(self.g.trains[5]['stops'], [3, 4]); self.assertEqual(jams.parked(), set())

    def test_they_go_back_to_their_own_line_when_somebody_takes_it_again(self):
        self.other(); self.goods(s1=(80, 0), s3=(50, 200)); self.shut(200); self.rest(5, 150, 'no taker'); self.days(60)
        for k in ('trouble', 'refused', 'shut'): del self.line[k]
        self.days(12); self.assertEqual(self.names(), ['start_stop']); self.assertEqual(self.g.trains[5]['stops'], [1, 2])

    def test_they_are_sold_only_when_no_line_can_use_them_and_never_with_a_load(self):
        self.other(); self.goods(s1=(80, 0), s3=(90, 0)); self.shut(400); self.rest(5, 300, 'no taker'); self.rest(6, 300, 'no taker', load=60); self.days(80); self.assertEqual(self.names(), []); self.days(40)
        self.assertEqual(self.g.sent, [('sell', {'vehicle': 5})]); self.days(400); self.assertEqual(self.names(), ['sell']); self.assertTrue(any('nobody takes their cargo' in s for s in self.said))

    def test_nothing_is_sold_while_another_line_takes_them_one_by_one(self):
        self.other(); jams.trip, old = lambda q, fast: 60, jams.trip; self.addCleanup(setattr, jams, 'trip', old); self.goods(s1=(80, 0), s3=(50, 200)); self.shut(400)
        for i in (5, 6, 7): self.rest(i, 300, 'no taker')
        self.days(300); self.assertNotIn('sell', self.names()); self.assertEqual(self.names().count('share_orders'), 3)

    def test_a_load_only_goes_where_it_is_wanted(self):
        self.other(); self.shut(400); self.rest(5, 300, 'no taker', load=60); cargo = lambda takes: [{'id': i, 'name': f'S{i}', 'tile': [10 * i, 10], 'cargo': [[1, 200, 50, t]]} for i, t in ((1, 0), (3, 0), (4, takes))]
        self.g.stations = lambda: cargo(0); self.days(200); self.assertEqual(self.names(), []); self.g.stations = lambda: cargo(1); self.days(30); self.assertEqual(self.names(), ['share_orders', 'skip_to', 'start_stop'])

    # -- sold
    def test_it_is_sold_when_nobody_needs_it(self):
        self.other(); self.goods(s1=(80, 0), s3=(80, 0)); self.g.train(1, [10, 10], loading=True, last_station=1); self.rest(5, 60); self.days(15); self.assertEqual(self.g.sent, []); self.days(30); self.assertEqual(self.names(), ['sell']); self.assertEqual(jams.parked(), set())

    def test_nothing_is_sold_while_cargo_waits_or_the_rating_is_low_or_without_permission(self):
        self.g.train(1, [10, 10], loading=True, last_station=1).train(2, [11, 10]).train(3, [12, 10]); self.rest(5, 200)
        self.goods(s1=(60, 0)); self.days(12); self.goods(s1=(80, 110)); self.days(21); self.assertNotIn('sell', self.names()); self.sells = False; self.goods(s1=(80, 0)); self.days(12); self.assertNotIn('sell', self.names())
        self.sells = True; self.days(6); self.assertIn('sell', self.names())

    def test_stop_ends_it_at_once(self):
        self.g.train(1, [10, 10], loading=True, last_station=1); self.rest(5, 200); config.STOP.write_text(''); self.days(12); self.assertEqual(self.g.sent, [])

    # -- found again
    def moved(self, phase='done'):
        self.line['state'] = 'moved'; self.other(stations=[1, 4]); self.g.trains[20]['stops'] = [1, 4]; (self.dir / 'moves.json').write_text(json.dumps({'moves': [{'old': 1, 'new': 2, 'phase': phase}], 'asked': {}})); self.goods(s1=(80, 0))
        import move; self.addCleanup(setattr, move, 'path', move.path); move.path = lambda: self.dir / 'moves.json'

    def test_trains_of_a_moved_line_are_found_and_sold(self):
        self.moved(); self.g.train(5, [12, 12], stopped=True, in_depot=True, units=[[7, 1, 0], [9, 1, 60]], length=48); self.days(6); self.assertEqual(jams.parked(), {5}); self.days(95); self.assertEqual(self.names(), ['sell'])

    def test_the_branch_of_a_move_that_was_undone(self):
        self.moved('undone'); self.line['state'] = 'running'; o = self.state['lines'][1]; o['state'] = 'parked'
        self.g.train(5, [12, 12], stopped=True, in_depot=True, stops=o['stations'], units=[[7, 1, 0], [9, 1, 60]], length=48); self.days(6); self.assertEqual(jams.parked(), {5})

    def test_nobody_else_parks_trains_while_a_move_does(self):
        for phase, busy in (('parking', {1, 2}), ('changing', {1, 2}), ('undoing', {1, 2}), ('trial', set()), ('done', set())): self.moved(phase); self.assertEqual(jams.renewing(), busy, phase)

    def test_not_before_the_move_is_closed(self): self.moved('trial'); self.g.train(5, [12, 12], stopped=True, in_depot=True); self.days(200); self.assertEqual(self.g.sent, []); self.assertEqual(jams.parked(), set())

    def log(self, *rows):
        with (self.dir / f'build_log_{config.PORT}.jsonl').open('w') as f:
            for name, i, *ok in rows: f.write(json.dumps({'event': 'post', 'name': name, 'args': {'vehicle': i}}) + '\n' + json.dumps({'event': 'reply', 'ok': not ok}) + '\n')

    def test_the_log_of_commands_tells_who_stopped_it(self):
        self.log(('start_stop', 1), ('start_stop', 1), ('start_stop', 2), ('to_depot', 3), ('to_depot', 4), ('start_stop', 4), ('to_depot', 5), ('to_depot', 5), ('to_depot', 6), ('sell', 6), ('start_stop', 7), ('to_depot', 7, 'refused'))
        self.assertEqual(workless.ours({1, 2, 3, 4, 5, 6, 7, 8}), {1, 3})

    def test_only_what_the_bot_stopped_is_picked_up(self):
        self.goods(s1=(80, 0)); self.g.train(1, [10, 10], loading=True, last_station=1).train(5, [12, 12], stopped=True, in_depot=True).train(6, [12, 12], stopped=True, in_depot=True); self.log(('start_stop', 5), ('to_depot', 5), ('start_stop', 6)); self.days(30)
        self.assertEqual(jams.parked(), {5}); self.assertEqual(sum('train 6 stands stopped' in s for s in self.said), 1); self.days(200); self.assertIn(6, self.g.trains); self.assertNotIn(5, self.g.trains)

    def test_a_train_the_player_stops_is_left_alone(self):
        self.goods(s1=(80, 0)); self.g.train(1, [10, 10], loading=True, last_station=1).train(5, [40, 10], speed=60); self.log(('to_depot', 5)); self.days(6); self.g.trains[5].update(stopped=True, in_depot=True, speed=0); self.days(300)
        self.assertEqual(self.g.sent, []); self.assertEqual(sum('not by me' in s for s in self.said), 1)

    # -- who needs no train more
    def ask(self): return workless.queued(self.line, self.g.vehicles(), self.g.stations())
    def test_trains_that_wait_on_average_are_enough(self):
        self.goods(s1=(80, 0)); self.g.train(1, [10, 10], loading=True, last_station=1); self.days(60); self.assertEqual(self.ask(), '')  # one that waits is good
        self.g.train(2, [11, 10]); self.days(90); self.assertIn('wait there for a load', self.ask()); self.goods(s1=(80, 500)); self.assertEqual(self.ask(), '')
    def test_a_train_that_rests_is_used_first(self): self.rest(5); self.assertIn('rest in a depot', self.ask())

    # -- putting to rest
    def test_the_rating_must_not_fall_by_it(self):
        self.crowd(12); self.days(60); n = len(jams.parked()); self.assertGreater(n, 5); self.g.rating = 60
        for v in self.g.trains.values(): v.update(speed=0 if v['stopped'] else 60, loading=False)
        self.days(120); self.assertLess(len(jams.parked()), n); self.assertTrue(jams.load()['floors']['1'] > 1); self.assertTrue(any('fell from 80% to 60%' in s for s in self.said))

    def test_one_always_waits_behind_the_one_that_loads(self):
        m = {'waits': {'1': {'mean': 3.2, 'since': 0, 'tick': 99 * DAY}}}; self.assertEqual(workless.lets_go(self.line, m, 9), 1); m['waits']['1']['mean'] = 1.4; self.assertEqual(workless.lets_go(self.line, m, 9), 0)


for name in dir(base.Jams):  # those are run by test_jams.py
    if name.startswith('test_') and name not in vars(Workless): setattr(Workless, name, None)
del base.Jams
if __name__ == '__main__': unittest.main()
