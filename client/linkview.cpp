/**
 * @file linkview.cpp What a player can see in the game's own windows, for the live map and the MCP server. Only reads, never a command.
 *
 * The answers have the shape of trainbot/game.py, which reads the same things from the memory of the official Windows game.
 */

#include "stdafx.h"
#include "linkview.h"
#include "openttd.h"
#include "company_base.h"
#include "company_func.h"
#include "network/network.h"
#include "network/network_base.h"
#include "network/network_func.h"
#include "cargotype.h"
#include "engine_base.h"
#include "engine_func.h"
#include "group.h"
#include "industry.h"
#include "order_base.h"
#include "signs_base.h"
#include "station_base.h"
#include "strings_func.h"
#include "subsidy_base.h"
#include "tile_map.h"
#include "timer/timer_game_calendar.h"
#include "town.h"
#include "vehicle_base.h"
#include "table/strings.h"

#include "safeguards.h"

using json = nlohmann::json;

static json XY(TileIndex tile)
{
	if (tile == INVALID_TILE) return nullptr;
	return {{"x", TileX(tile)}, {"y", TileY(tile)}};
}

static json ViewClients()
{
	json rows = json::array();
	for (const NetworkClientInfo *ci : NetworkClientInfo::Iterate()) {
		rows.push_back({{"name", ci->client_name}, {"company", Company::IsValidID(ci->client_playas) ? json(ci->client_playas.base()) : json(nullptr)},
				{"is_you", ci->client_id == _network_own_client_id}});
	}
	return rows;
}

static json ViewEconomy(const CompanyEconomyEntry &e)
{
	json delivered = json::array(); // [cargo, amount]
	for (const CargoSpec *cs : CargoSpec::Iterate()) {
		if (uint n = e.delivered_cargo[cs->Index()]; n > 0) delivered.push_back({to_underlying(cs->Index()), n});
	}
	return {{"income", static_cast<int64_t>(e.income)}, {"expenses", -static_cast<int64_t>(e.expenses)}, {"performance", e.performance_history},
			{"company_value", static_cast<int64_t>(e.company_value)}, {"delivered", std::move(delivered)}};
}

static json ViewCompanies()
{
	json rows = json::array();
	for (const Company *c : Company::Iterate()) {
		json years = json::array(), vehicles = json::array();
		for (size_t y = 0; y < 2; y++) {
			json year = json::array();
			for (size_t i = 0; i < to_underlying(ExpensesType::End); i++) year.push_back(-static_cast<int64_t>(c->yearly_expenses[y][static_cast<ExpensesType>(i)]));
			years.push_back(std::move(year));
		}
		for (VehicleType t = VehicleType::Begin; t < VehicleType::CompanyEnd; t++) vehicles.push_back(c->group_all[t].num_vehicle);
		rows.push_back({{"id", c->index.base()}, {"name", GetString(STR_COMPANY_NAME, c->index)}, {"president", GetString(STR_PRESIDENT_NAME, c->index)},
				{"is_ai", c->is_ai}, {"money", static_cast<int64_t>(c->money)}, {"loan", static_cast<int64_t>(c->current_loan)},
				{"founded", c->inaugurated_year.base()}, {"months_of_bankruptcy", c->months_of_bankruptcy}, {"headquarters", XY(c->location_of_HQ)},
				{"vehicles", std::move(vehicles)}, {"years", std::move(years)}, {"this_quarter", ViewEconomy(c->cur_economy)},
				{"last_quarter", c->num_valid_stat_ent > 0 ? ViewEconomy(c->old_economy[0]) : json(nullptr)}});
	}
	return rows;
}

static json ViewTowns()
{
	json rows = json::array();
	for (const Town *t : Town::Iterate()) {
		json ratings = json::array(), supplied = json::array();
		for (const Company *c : Company::Iterate()) if (t->have_ratings.Test(c->index)) ratings.push_back({c->index.base(), t->ratings[c->index]});
		for (const auto &p : t->supplied) {
			if (IsValidCargoType(p.cargo)) supplied.push_back({to_underlying(p.cargo), p.history[LAST_MONTH].production, p.history[LAST_MONTH].transported});
		}
		rows.push_back({{"id", t->index.base()}, {"name", GetString(STR_TOWN_NAME, t->index)}, {"population", t->cache.population}, {"houses", t->cache.num_houses},
				{"is_city", t->larger_town}, {"location", XY(t->xy)}, {"growing", t->flags.Test(TownFlag::IsGrowing)},
				{"growth_rate", t->growth_rate == TOWN_GROWTH_RATE_NONE ? json(nullptr) : json(t->growth_rate)}, {"ratings", std::move(ratings)}, {"supplied", std::move(supplied)}});
	}
	return rows;
}

static json ViewIndustries()
{
	json rows = json::array();
	for (const Industry *i : Industry::Iterate()) {
		json made = json::array(), takes = json::array();
		for (const auto &p : i->produced) {
			if (IsValidCargoType(p.cargo)) made.push_back({to_underlying(p.cargo), p.history[LAST_MONTH].production, p.history[LAST_MONTH].transported});
		}
		for (const auto &a : i->accepted) if (IsValidCargoType(a.cargo)) takes.push_back(to_underlying(a.cargo));
		rows.push_back({{"id", i->index.base()}, {"name", GetString(STR_INDUSTRY_NAME, i->index)}, {"type", i->type},
				{"town", i->town == nullptr ? json(nullptr) : json(GetString(STR_TOWN_NAME, i->town->index))}, {"location", XY(i->location.tile)},
				{"produces", std::move(made)}, {"accepts", std::move(takes)}});
	}
	return rows;
}

static json ViewStations()
{
	json rows = json::array();
	for (const Station *st : Station::Iterate()) {
		json goods = json::array(); // [cargo, waiting, rating in percent]
		for (const CargoSpec *cs : CargoSpec::Iterate()) {
			const GoodsEntry &ge = st->goods[cs->Index()];
			if (ge.HasRating()) goods.push_back({to_underlying(cs->Index()), ge.HasData() ? ge.TotalCount() : 0, (ge.rating * 100 + 127) / 255});
		}
		rows.push_back({{"id", st->index.base()}, {"name", GetString(STR_STATION_NAME, st->index)}, {"owner_id", st->owner.base()}, {"location", XY(st->xy)},
				{"facilities", st->facilities.base()}, {"cargo", std::move(goods)}});
	}
	return rows;
}

/** Name of the station or waypoint an order goes to, or null. */
static json OrderStation(const Order &o)
{
	if (!o.IsType(OT_GOTO_STATION) && !o.IsType(OT_LOADING) && !o.IsType(OT_GOTO_WAYPOINT) && !o.IsType(OT_IMPLICIT)) return nullptr;
	const BaseStation *st = BaseStation::GetIfValid(o.GetDestination().ToStationID());
	if (st == nullptr) return nullptr;
	return GetString(Station::IsExpected(st) ? STR_STATION_NAME : STR_WAYPOINT_NAME, st->index);
}

/** Whole vehicles, not wagons. Optional: only of one "owner", only of one "type". */
static json ViewVehicles(const json &a)
{
	json rows = json::array();
	for (const Vehicle *v : Vehicle::Iterate()) {
		if (v->type >= VehicleType::CompanyEnd || !v->IsPrimaryVehicle()) continue;
		if (a.contains("owner") && v->owner.base() != a["owner"].get<uint>()) continue;
		if (a.contains("type") && to_underlying(v->type) != a["type"].get<uint>()) continue;
		std::map<uint, std::pair<uint, uint>> load; // cargo -> loaded, capacity
		uint parts = 0;
		for (const Vehicle *u = v; u != nullptr; u = u->Next()) {
			parts++;
			if (u->cargo_cap == 0) continue;
			auto &[stored, room] = load[to_underlying(u->cargo_type)];
			stored += u->cargo.StoredCount();
			room += u->cargo_cap;
		}
		json cargo = json::array();
		for (const auto &[c, n] : load) cargo.push_back({c, n.first, n.second});
		rows.push_back({{"id", v->index.base()}, {"type", to_underlying(v->type)}, {"number", v->unitnumber}, {"name", v->name.empty() ? json(nullptr) : json(v->name)},
				{"owner_id", v->owner.base()}, {"engine", GetString(STR_ENGINE_NAME, PackEngineNameDParam(v->engine_type, EngineNameContext::PurchaseList))}, {"parts", parts},
				{"location", {{"x", v->x_pos / static_cast<int>(TILE_SIZE)}, {"y", v->y_pos / static_cast<int>(TILE_SIZE)}}}, {"speed", v->cur_speed},
				{"stopped", v->vehstatus.Test(VehState::Stopped)}, {"crashed", v->vehstatus.Test(VehState::Crashed)}, {"lost", v->vehicle_flags.Test(VehicleFlag::PathfinderLost)},
				{"hidden", v->vehstatus.Test(VehState::Hidden)}, {"profit", static_cast<int64_t>(v->GetDisplayProfitThisYear())},
				{"profit_last", static_cast<int64_t>(v->GetDisplayProfitLastYear())}, {"value", static_cast<int64_t>(v->value)}, {"age", v->age.base()}, {"max_age", v->max_age.base()},
				{"reliability", v->reliability}, {"breakdowns", v->breakdowns_since_last_service}, {"order", to_underlying(v->current_order.GetType())},
				{"station", OrderStation(v->current_order)}, {"cargo", std::move(cargo)}});
	}
	return rows;
}

static json ViewOrders(const json &a)
{
	const Vehicle *v = Vehicle::GetIfValid(VehicleID{a.at("vehicle").get<uint32_t>()});
	if (v == nullptr) throw std::runtime_error("no vehicle with that id");
	json rows = json::array();
	for (const Order &o : v->Orders()) rows.push_back({to_underlying(o.GetType()), rows.size() == v->cur_real_order_index, OrderStation(o)});
	return rows;
}

static json ViewSubsidies()
{
	auto place = [](const Source &s) -> std::string {
		if (s.type == SourceType::Industry && Industry::IsValidID(s.ToIndustryID())) return GetString(STR_INDUSTRY_NAME, s.ToIndustryID());
		if (s.type == SourceType::Town && Town::IsValidID(s.ToTownID())) return GetString(STR_TOWN_NAME, s.ToTownID());
		return fmt::format("headquarters {}", s.id);
	};
	json rows = json::array();
	for (const Subsidy *s : Subsidy::Iterate()) {
		rows.push_back({{"cargo", to_underlying(s->cargo_type)}, {"from", place(s->src)}, {"to", place(s->dst)}, {"months_left", s->remaining},
				{"awarded_to", s->IsAwarded() ? json(s->awarded.base()) : json(nullptr)}});
	}
	return rows;
}

static json ViewSigns()
{
	json rows = json::array();
	for (const Sign *s : Sign::Iterate()) {
		rows.push_back({{"text", s->name}, {"owner_id", s->owner.base()}, {"location", {{"x", s->x / static_cast<int>(TILE_SIZE)}, {"y", s->y / static_cast<int>(TILE_SIZE)}}}});
	}
	return rows;
}

/** Whole rows of the map for a picture: type byte, height, m1 and m5 of every tile, as hexadecimal text. */
static json ViewMap(const json &a)
{
	const uint y = a.at("y").get<uint>(), h = a.at("h").get<uint>();
	if (h == 0 || y >= Map::SizeY() || h > Map::SizeY() - y || h * Map::SizeX() > 1 << 18) throw std::runtime_error("bad rows");
	static constexpr std::string_view digits = "0123456789abcdef";
	std::string out;
	out.reserve(static_cast<size_t>(h) * Map::SizeX() * 8);
	for (uint j = y; j < y + h; j++) {
		for (uint i = 0; i < Map::SizeX(); i++) {
			Tile t(TileXY(i, j));
			for (uint8_t b : {static_cast<uint8_t>(t.type()), static_cast<uint8_t>(t.height()), static_cast<uint8_t>(t.m1()), static_cast<uint8_t>(t.m5())}) {
				out += digits[b >> 4];
				out += digits[b & 15];
			}
		}
	}
	return out;
}

std::optional<json> LinkView(const std::string &op, const json &a)
{
	auto answer = [](json &&data) { return json{{"ok", true}, {"data", std::move(data)}}; };
	if (op == "view_clients") return answer(ViewClients());
	if (op == "view_companies") return answer(ViewCompanies());
	if (op == "view_towns") return answer(ViewTowns());
	if (op == "view_industries") return answer(ViewIndustries());
	if (op == "view_stations") return answer(ViewStations());
	if (op == "view_vehicles") return answer(ViewVehicles(a));
	if (op == "view_orders") return answer(ViewOrders(a));
	if (op == "view_subsidies") return answer(ViewSubsidies());
	if (op == "view_signs") return answer(ViewSigns());
	if (op == "view_map") return answer(ViewMap(a));
	return std::nullopt;
}
