"""Founding industries: only where it pays, once, and on land that is free."""
import json
import unittest
from unittest import mock

import test_strategy as base
import fund
import strategy
import world
from builder import Halt

industry, Island = base.industry, base.Island
MINE = {"type": 0, "name": "Coal mine", "cost": 400_000, "raw": True, "accepts": [], "produces": [[1, 15]], "layouts": [[4, 4]]}
PLANT = {"type": 1, "name": "Power station", "cost": 300_000, "raw": False, "accepts": [1], "produces": [], "layouts": [[4, 4]]}


class Land(Island):
    """An island where industries can be founded, except at x below `shut`."""
    kinds, shut = [MINE, PLANT], 0

    def call(self, op, **a):
        if op == "industry_types": return {"types": self.kinds}
        if op == "test_many" and a["cmds"][0]["name"] == "fund_industry": return {"results": [self.cmd(q["name"], q["args"], True) for q in a["cmds"]]}
        return super().call(op, **a)

    def test_many(self, cmds): return self.call("test_many", cmds=cmds)["results"] if cmds[0]["name"] == "fund_industry" else super().test_many(cmds)

    def cmd(self, name, args, test=True):
        if name != "fund_industry": return super().cmd(name, args, test)
        if args["tile"][0] < self.shut: return {"ok": False, "error": "... site unsuitable"}
        cost = next(t["cost"] for t in self.kinds if t["type"] == args["type"])
        if not test: self.money -= cost; self.works.append(industry(50 + len(self.works), "New works", tuple(args["tile"]), [(1, 130, 0)] if args["type"] == 0 else [], takes=[1] * (args["type"] == 1)) | {"type": args["type"]})
        return {"ok": True, "cost": cost} | ({} if test else {"posted": True})


class Fund(base.FirstLine):
    def main_line(self, g):
        """A double main line from the mine to the plant."""
        f = strategy.config.DATA / "mainline_1.json"; f.write_text(json.dumps({"lanes": {"out": [[20 + n, 24, 2, 2, 0] for n in range(100)]}}), encoding="utf-8")
        state = {"lines": [{"id": 1, "src": 0, "dst": 1, "cargo": 1, "state": "running", "double": True, "a": "Mine", "b": "Plant"}], "main": 1, "track_price": 300}
        strategy.save(state); return state

    def test_a_new_mine_beside_the_main_line(self):
        g = Land(money=5_000_000); state = self.main_line(g); found = fund.options(g, state, 15)
        self.assertEqual(len(found), 1); o = found[0]; self.assertEqual(o.data["type"], 0); had = len(g.works)
        fund.do(g, o, state); self.assertEqual(len(g.works), had + 1); self.assertLess(g.money, 5_000_000 - 399_000)
        self.assertEqual(len(strategy.load()["funded"]["done"]), 1); self.assertEqual(fund.options(g, state, 15), [])  # one at a time

    def test_nothing_is_founded_without_the_money_or_when_it_takes_too_long(self):
        g = Land(money=50_000); state = self.main_line(g); self.assertEqual(fund.options(g, state, 15), [])
        g.money = 5_000_000; self.assertEqual(fund.options(g, state, .6), [])
        self.assertEqual(fund.options(Land(money=5_000_000), {"lines": []}, 15), [])  # first a line that runs

    def test_a_plant_for_coal_that_has_no_destination(self):
        g = Land(money=5_000_000, industries=[industry(0, "Mine", (20, 20), [(1, 160, 0)]), industry(1, "Plant", (120, 100), takes=[1]), industry(2, "Lone mine", (20, 130), [(7, 200, 0)])])
        g.kinds = [PLANT | {"accepts": [7], "name": "Sawmill"}]; state = self.main_line(g); found = fund.options(g, state, 15)
        self.assertEqual([o.data["name"] for o in found], ["Sawmill"])
        g.works.append(industry(3, "Sawmill", (120, 130), takes=[7])); self.assertEqual(fund.options(g, state, 15), [])  # there is one already

    def test_without_free_land_nothing_is_paid_and_the_place_is_left_alone(self):
        g = Land(money=5_000_000); state = self.main_line(g); o = fund.options(g, state, 15)[0]; g.shut = 999
        with self.assertRaises(Halt): fund.do(g, o, state)
        self.assertEqual(g.money, 5_000_000); self.assertEqual([x for x in fund.options(g, state, 15) if x.data["at"] == o.data["at"]], [])

    def test_a_client_that_does_not_know_it(self):
        g = Land(money=5_000_000); state = self.main_line(g)
        with mock.patch.object(g, "call", side_effect=lambda op, real=g.call, **a: (_ for _ in ()).throw(fund.BridgeError("unknown op")) if op == "industry_types" else real(op, **a)): self.assertEqual(fund.options(g, state, 15), [])


for name in [n for n in dir(base.FirstLine) if n.startswith("test")]: setattr(Fund, name, None)  # only the set-up is shared
del base.FirstLine

if __name__ == "__main__": unittest.main()
