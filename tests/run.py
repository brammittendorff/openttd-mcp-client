"""The large things that must work, in plain words. Run this before every commit:

  python tests/run.py          the large things
  python tests/run.py --all    every detailed test as well (also what GitHub runs)
  python tests/run.py trains   only the lines with this word

Everything runs against a fake game on this PC: no server, no money, no network. Each line below is one promise of the bot and the tests that prove it.
"""
import concurrent.futures, os, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LARGE = {
    'Starting a company': {
        'A new company takes the loan and builds long double lines': 'strategy: a_new_company_first_takes_the_maximum_loan, starts_with_long_double_lines_for_the_whole_loan',
        'The coal line is built and its trains load fully at the mine': 'strategy: coal_line_is_built_and_loads_fully_at_the_mine_only',
        'A rich company finds its first line at once, with the fastest rail': 'strategy: a_rich_company_without_a_line_plans_its_first_one_at_once, a_rich_company_starts_with_the_fastest_rail_type',
        'A huge map with many towns does not stop the bot': 'strategy: a_map_with_many_towns, of_many_routes_the_promising_ones_are_worked_out',
        'A look without --build changes nothing': 'strategy: dry_run_changes_nothing',
    },
    'Growing': {
        'New money builds the next line by itself': 'strategy: new_money_builds_the_next_line_by_itself',
        'More mines join one main line to one destination': 'strategy: a_second_mine_joins_the_first_line_instead_of_getting_its_own, a_round_of_the_growth_loop_ends_well_after_a_source_joined; gather: all_go_to_one_place_one_after_the_other_and_the_station_grows_first',
        'A full destination gets a second one': 'strategy: a_full_destination_gets_a_second_one',
        'Extra trains come where cargo waits, and only there': 'strategy: more_trains_only_while_cargo_waits',
        'An industry is founded where that pays, once': 'fund: a_new_mine_beside_the_main_line, without_free_land_nothing_is_paid_and_the_place_is_left_alone',
        'The loan is repaid when the income is steady': 'strategy: repays_only_when_the_income_is_steady',
    },
    'Stations': {
        'A station grows while trains use it, and no train is trapped': 'stations: it_grows_without_trapping_a_train, no_train_is_ever_trapped_while_the_station_grows',
        'An end station grows with what its mines make': 'stations: an_end_station_looks_at_what_its_sources_make',
        'Every platform has a way in and a way out': 'stations: every_platform_has_its_own_way_in_and_out',
        'An interrupted rebuild is finished': 'stations: an_interrupted_rebuild_is_finished',
    },
    'Track': {
        'A depot on a side track beside each main track, and the line stays free': 'depots: one_beside_each_track_opposite_each_other, a_train_gets_in_and_out_and_never_onto_the_wrong_track, in_the_middle_and_longer_for_longer_trains',
        'Signals stand every two tiles, and no waiting train blocks a junction': 'signals: every_second_tile_but_not_behind_a_junction',
        'A short corner is replaced by one of half a train, while trains drive on': 'bends: both_lanes_get_corners_of_half_a_train, the_old_way_stays_while_a_train_is_on_it, a_branch_or_a_signal_is_never_torn_away',
        'Two tracks lie side by side and no train meets another head-on': 'strategy: lanes_are_adjacent_and_never_head_on',
        'Bridges and tunnels lie side by side': 'strategy: bridges_lie_side_by_side, tunnels_lie_side_by_side',
        'Another line joins without crossing the main line on the level': 'merge: links_never_cross_on_the_level_and_signals_leave_room',
        'The main line is not touched until the switch, and can go back': 'merge: main_line_is_untouched_until_the_switch_and_after_back, interrupted_switch_can_go_on_or_back',
    },
    'Ratings': {
        'One train always waits where the production can grow': 'ratings: where_the_production_can_grow_one_train_always_waits',
        'A low rating with cargo waiting gets a remedy': 'ratings: trains_where_a_heap_lies, a_low_rating_with_cargo_and_nobody_loading',
        'A statue only when it pays': 'ratings: a_statue_only_with_money_to_spare_and_when_it_pays_back_soon',
    },
    'Keeping trains running': {
        'A lost train finds a station it can reach': 'jams: lost_train_goes_to_the_station_it_can_reach',
        'Broken track is repaired': 'jams: broken_track_is_repaired_once_and_reported_once',
        'A full end station gets no more trains': 'jams: full_end_station_slows_every_line_that_ends_there; strategy: no_more_trains_where_trains_stand_still',
        'Trains without work go to a line that needs them': 'workless: it_moves_to_a_line_that_needs_it',
    },
    'New trains and rails': {
        'Worn out trains are replaced': 'renewal: worn_out_trains_go_first_whatever_the_new_ones_earn_when_money_lies_idle',
        'Electric rail first, then the engines': 'renewal: electric_rail_first_then_the_engines',
        'Monorail and maglev: every train has a successor before it is sold': 'renewal: monorail_gives_every_train_a_successor_before_it_is_sold',
        'Nothing is started that cannot be paid': 'renewal: nothing_is_started_that_cannot_be_paid',
    },
    'Money and safety': {
        'Nothing is ever bought twice': 'builder: train_resume_and_no_double_buy, a_purchase_that_never_appears_is_not_repeated_for_ever',
        'The bot stops when it is in another company': 'builder: company_change_halts_midway',
        'The STOP file ends everything': 'renewal: stop_file_and_wrong_company; workless: stop_ends_it_at_once',
        'After an interruption the bot goes on where it was': 'strategy: interrupted_build_is_finished; gather: an_interrupted_run_goes_on_where_it_was',
        'One mistake does not stop the rest': 'strategy: a_mistake_in_buying_trains_does_not_stop_the_rest_of_the_look',
    },
}
WHOLE = ('watch', 'live_control', 'service')  # quick files that are large things as a whole: coming back into the game, the buttons of the live map, the name


def run(name, tests=()):
    """(ok, seconds, output) of some tests of one file, or of all of them."""
    began = time.time(); env = {**os.environ, 'PYTHONIOENCODING': 'utf-8', 'PYTHONPATH': os.pathsep.join([str(HERE), str(HERE.parent / 'trainbot')])}
    what = [f'test_{name}.py', *(x for t in tests for x in ('-k', f'test_{t}'))]
    r = subprocess.run([sys.executable, '-B', *what], cwd=HERE, env=env, capture_output=True, text=True, encoding='utf-8', errors='replace')
    count = next((int(l.split()[1]) for l in r.stderr.splitlines() if l.startswith('Ran ')), 0)
    return r.returncode == 0 and count >= max(1, len(tests)), time.time() - began, r.stderr if count >= len(tests) else f'{r.stderr}\nonly {count} of {len(tests)} tests were found'


def main(words):
    began = time.time(); every = '--all' in words; words = [w.lower() for w in words if not w.startswith('-')]; bad = []
    with concurrent.futures.ThreadPoolExecutor(max(2, (os.cpu_count() or 4) // 2)) as pool:  # half of the PC: it stays usable
        jobs = []
        if not every:
            for area, lines in LARGE.items():
                for text, spec in lines.items():
                    if words and not any(w in f'{area} {text}'.lower() for w in words): continue
                    jobs.append((area, text, [pool.submit(run, f.strip(), [t.strip() for t in names.split(',')]) for f, names in (p.split(':') for p in spec.split(';'))]))
        names = sorted(p.stem[5:] for p in HERE.glob('test_*.py')) if every else () if words else WHOLE
        jobs += [('Every detailed test' if every else 'Around it', f'test_{n}.py', [pool.submit(run, n)]) for n in names]
        last = None
        for area, text, parts in jobs:
            if area != last: print(f'\n{area}'); last = area
            done = [p.result() for p in parts]; ok = all(d[0] for d in done)
            print(f"  {'ok  ' if ok else 'FAIL'}  {text}  ({max(d[1] for d in done):.1f} s)", flush=True)
            if not ok: bad.append((text, '\n'.join(d[2] for d in done if not d[0])))
    for text, out in bad: print(f'\n--- {text}\n{out[-2500:]}')
    print(f"\n{len(jobs) - len(bad)} of {len(jobs)} work, {time.time() - began:.0f} s"); return 1 if bad or not jobs else 0


if __name__ == '__main__':
    if '-h' in sys.argv or '--help' in sys.argv: print(__doc__); sys.exit()
    sys.stdout.reconfigure(encoding='utf-8', errors='replace'); sys.exit(main(sys.argv[1:]))
