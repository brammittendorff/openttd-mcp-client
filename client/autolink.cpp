/**
 * @file autolink.cpp Local automation link.
 *
 * Disabled unless both OTTD_BRIDGE_PORT and OTTD_BRIDGE_TOKEN are set. Listens on 127.0.0.1 only.
 * Every action goes through Command<>::Post, exactly like a click in the GUI, so the server validates it.
 */

#include "stdafx.h"
#include "autolink.h"
#include "linkview.h"
#include "openttd.h"
#include "command_func.h"
#include "company_base.h"
#include "company_func.h"
#include "core/backup_type.hpp"
#include "settings_type.h"
#include "network/core/os_abstraction.h"
#include "network/network.h"
#include "network/network_func.h"
#include "network/network_client.h"
#include "network/network_base.h"
#include "rail_cmd.h"
#include "station_cmd.h"
#include "tree_cmd.h"
#include "tree_map.h"
#include "landscape_cmd.h"
#include "terraform_cmd.h"
#include "tunnelbridge_cmd.h"
#include "train_cmd.h"
#include "vehicle_cmd.h"
#include "order_cmd.h"
#include "timetable_cmd.h"
#include "depot_map.h"
#include "bridge_map.h"
#include "tile_map.h"
#include "strings_func.h"
#include "station_base.h"
#include "newgrf_station.h"
#include "engine_func.h"
#include "vehicle_base.h"
#include "engine_base.h"
#include "train.h"
#include "depot_base.h"
#include "timer/timer_game_calendar.h"
#include "timer/timer_game_tick.h"
#include "landscape.h"
#include "town.h"
#include "town_cmd.h"
#include "vehiclelist.h"
#include "rail_map.h"
#include "town_map.h"
#include "house.h"
#include "industry.h"
#include "industrytype.h"
#include "industry_cmd.h"
#include "cargotype.h"
#include "economy_func.h"
#include "misc_cmd.h"
#include "bridge.h"
#include "rail.h"
#include "autoreplace_cmd.h"
#include "settings_cmd.h"
#include "group.h"
#include "group_cmd.h"
#include "station_func.h"
#include "engine_type.h"
#include "pbs.h"
#include "vehicle_func.h"
#include "pathfinder/follow_track.hpp"
#include "3rdparty/nlohmann/json.hpp"
#include "table/strings.h"

#include <charconv>
#include <cstdlib>
#include <fstream>
#include <set>
#include <thread>

#include "safeguards.h"

using json = nlohmann::json;

/** One program that is connected to the link. */
struct BridgeClient {
	SOCKET sock = INVALID_SOCKET;
	std::string in{}; ///< Received text that is not handled yet.
	bool authed = false; ///< It sent the token.
	bool viewer = false; ///< It asked to look only: no commands, and it does not keep others waiting.
};

static SOCKET _bridge_listen = INVALID_SOCKET;
static std::vector<BridgeClient> _bridge_clients;
static std::string _bridge_token;
static bool _bridge_off = false;

static constexpr size_t MAX_REQUEST = 1 << 20; ///< Longest accepted request line.
static constexpr size_t MAX_LINKS = 8; ///< Others wait until one leaves.

static void BridgeDrop(BridgeClient &c)
{
	if (c.sock != INVALID_SOCKET) closesocket(c.sock);
	c.sock = INVALID_SOCKET;
}

static void BridgeSend(BridgeClient &c, const json &j)
{
	std::string s = j.dump(-1, ' ', false, json::error_handler_t::replace) + "\n";
	size_t done = 0;
	int stalls = 0;
	while (done < s.size()) {
		auto n = send(c.sock, s.data() + done, static_cast<int>(s.size() - done), 0);
		if (n > 0) {
			done += n;
			stalls = 0;
		} else if (NetworkError::GetLast().WouldBlock() && ++stalls < 1000) {
			std::this_thread::sleep_for(std::chrono::milliseconds(1));
		} else {
			BridgeDrop(c);
			return;
		}
	}
}

static TileIndex ArgTile(const json &a, const char *key = "tile")
{
	const json &t = a.at(key);
	uint x = t.at(0).get<uint>();
	uint y = t.at(1).get<uint>();
	if (x >= Map::SizeX() || y >= Map::SizeY()) throw std::runtime_error("tile outside map");
	return TileXY(x, y);
}

/** What lies before a train: up to the next signal, platform or depot on every branch. */
struct TrackAhead {
	std::set<uint> by; ///< Trains that hold a part of it.
	json ends = json::array(); ///< [kind, x, y] of every place that can be reached freely, and of dead ends.
	bool open = false; ///< At least one free way leads to a signal, platform or depot.
	bool held = false; ///< Some part is reserved or occupied.
	uint tiles = 0; ///< Free pieces of track that were followed.
};

/**
 * Follow the track from a position, without going past the next signal. The signal right in front counts as the one the train waits for.
 * @param v The train, for its owner and rail type.
 * @param tile Where to start.
 * @param trackdir Direction to start in.
 * @return What was found.
 */
static TrackAhead LookAhead(const Train *v, TileIndex tile, Trackdir trackdir)
{
	TrackAhead out;
	std::set<std::pair<uint32_t, uint8_t>> seen;
	std::vector<std::pair<TileIndex, Trackdir>> todo{{tile, trackdir}};
	bool first = true;
	auto end = [&](const char *kind, TileIndex t) { out.ends.push_back({kind, TileX(t), TileY(t)}); };
	/* Is this track on this tile taken? Remember by whom. */
	auto taken = [&](TileIndex t, Track track) {
		bool res = false;
		TrackBits reserved = GetReservedTrackbits(t);
		if (reserved.Test(track) || (reserved.Any() && TracksOverlap(reserved | track))) {
			res = true;
			for (Track r : reserved) {
				if (const Train *u = GetTrainForReservation(t, r); u != nullptr && u->index != v->index) out.by.insert(u->index.base());
			}
		}
		for (const Vehicle *u : VehiclesOnTile(t)) {
			if (u->type != VehicleType::Train || u->First() == v) continue;
			TrackBits on = Train::From(u)->track;
			if (on != Track::Wormhole && !IsTileType(t, TileType::Station) && !on.Test(track) && !TracksOverlap(on | track)) continue;
			res = true;
			out.by.insert(u->First()->index.base());
		}
		return res;
	};

	while (!todo.empty() && seen.size() < 2000) {
		auto [from, td] = todo.back();
		todo.pop_back();
		CFollowTrackRail ft(v);
		if (!ft.Follow(from, td)) {
			end("end", from);
			continue;
		}
		if (_settings_game.pf.forbid_90_deg) ft.new_td_bits.Reset(TrackdirCrossesTrackdirs(td));
		for (Trackdir next : ft.new_td_bits) {
			Track track = TrackdirToTrack(next);
			TileIndex t = ft.new_tile;
			if (!seen.emplace(t.base(), to_underlying(next)).second) continue;
			if (HasOnewaySignalBlockingTrackdir(t, next)) {
				end("oneway", t);
				continue;
			}
			if (!first && IsTileType(t, TileType::Railway) && HasSignalOnTrackdir(t, next)) {
				out.open = true;
				end("signal", from);
				continue;
			}
			bool busy = taken(t, track);
			if (ft.is_station) {
				/* The follower jumps to the far end of the platform; look at the tiles in between too. */
				TileIndexDiff diff = TileOffsByDiagDir(ft.exitdir);
				for (int i = 1; i <= ft.tiles_skipped; i++) busy |= taken(t - diff * i, track);
			}
			if (busy) {
				out.held = true;
				continue;
			}
			out.tiles += 1 + ft.tiles_skipped;
			if (ft.is_station || IsRailDepotTile(t)) {
				out.open = true;
				end(ft.is_station ? "platform" : "depot", t);
				continue;
			}
			todo.emplace_back(t, next);
		}
		first = false;
	}
	return out;
}

static TrackAhead LookBeforeTrain(const Train *v)
{
	PBSTileInfo at = FollowTrainReservation(v);
	return LookAhead(v, at.tile, at.trackdir);
}

/**
 * Test a command, and post it when the test succeeds and it is not a dry run.
 * @tparam Tcmd The command.
 * @param test Only estimate.
 * @param args Arguments of the command.
 * @return Result with ok, cost and error.
 */
template <Commands Tcmd, typename... Targs>
static json Run(bool test, Targs... args)
{
	json out;
	CommandCost cost;
	{
		Backup<CompanyID> cur_company(_current_company, _local_company);
		cost = ExtractCommandCost(Command<Tcmd>::Do(CommandFlagsToDCFlags(GetCommandFlags<Tcmd>()), args...));
		cur_company.Restore();
	}
	out["ok"] = cost.Succeeded();
	out["cost"] = static_cast<int64_t>(cost.GetCost());
	if (cost.Failed()) {
		out["error"] = cost.GetErrorMessage() == INVALID_STRING_ID ? std::string("unknown") : GetString(cost.GetErrorMessage());
		return out;
	}
	if (!test) {
		const Company *c = Company::Get(_local_company);
		if (cost.GetCost() > 0 && cost.GetCost() > c->money) {
			out["ok"] = false;
			out["error"] = "not enough money";
			return out;
		}
		if constexpr (GetCommandFlags<Tcmd>().Test(CommandFlag::Location)) {
			out["posted"] = Command<Tcmd>::Post(TileIndex{}, args...);
		} else {
			out["posted"] = Command<Tcmd>::Post(args...);
		}
	}
	return out;
}

static json DoCommandRequest(const std::string &name, const json &a, bool test)
{
	auto rt = [&]() { return static_cast<RailType>(a.at("railtype").get<uint8_t>()); };
	auto trk = [&]() {
		uint8_t t = a.at("track").get<uint8_t>();
		if (t >= to_underlying(Track::End)) throw std::runtime_error("bad track");
		return static_cast<Track>(t);
	};
	auto veh = [&](const char *key = "vehicle") { return VehicleID{a.at(key).get<uint32_t>()}; };

	if (name == "track") return Run<Commands::BuildRail>(test, ArgTile(a), rt(), trk(), false);
	if (name == "remove_track") return Run<Commands::RemoveRail>(test, ArgTile(a), trk());
	if (name == "track_line") return Run<Commands::BuildRailLong>(test, ArgTile(a, "end"), ArgTile(a), rt(), trk(), false, true);
	if (name == "clear") return Run<Commands::LandscapeClear>(test, ArgTile(a));
	if (name == "level") return Run<Commands::LevelLand>(test, ArgTile(a, "end"), ArgTile(a), false, LevelMode::Level);
	/* The corners from tile to end one step down: the mouth of a tunnel under flat land. */
	if (name == "lower") return Run<Commands::LevelLand>(test, ArgTile(a, "end"), ArgTile(a), false, LevelMode::Lower);
	if (name == "trees") return Run<Commands::PlantTree>(test, ArgTile(a, "end"), ArgTile(a), static_cast<uint8_t>(TREE_INVALID), false);
	if (name == "depot") return Run<Commands::BuildRailDepot>(test, ArgTile(a), rt(), static_cast<DiagDirection>(a.at("dir").get<uint8_t>() & 3));
	if (name == "signal") {
		return Run<Commands::BuildSignal>(test, ArgTile(a), trk(), SignalType::PathOneWay, SignalVariant::Electric, false, false, false,
				SignalType::PathOneWay, SignalType::PathOneWay, static_cast<uint8_t>(a.value("cycles", 0)), static_cast<uint8_t>(0));
	}
	if (name == "station") {
		return Run<Commands::BuildRailStation>(test, ArgTile(a), rt(), a.at("axis").get<uint8_t>() != 0 ? Axis::Y : Axis::X,
				a.at("platforms").get<uint8_t>(), a.at("length").get<uint8_t>(), STAT_CLASS_DFLT, static_cast<uint16_t>(0),
				a.contains("join") ? StationID{a.at("join").get<uint16_t>()} : NEW_STATION, a.contains("join"));
	}
	if (name == "bridge") {
		return Run<Commands::BuildBridge>(test, ArgTile(a, "end"), ArgTile(a), TransportType::Rail, static_cast<BridgeType>(a.at("bridge").get<uint8_t>()), rt(), INVALID_ROADTYPE);
	}
	if (name == "tunnel") return Run<Commands::BuildTunnel>(test, ArgTile(a), TransportType::Rail, rt(), INVALID_ROADTYPE);
	/* The only town action offered on purpose: no bribes, no exclusive rights. */
	if (name == "fund") return Run<Commands::TownAction>(test, TownID{a.at("town").get<uint16_t>()}, TownAction::FundBuildings);
	if (name == "statue") return Run<Commands::TownAction>(test, TownID{a.at("town").get<uint16_t>()}, TownAction::BuildStatue);
	/* Fund an industry at a place, as in the window "Fund new industry". */
	if (name == "fund_industry") {
		const uint type = a.at("type").get<uint>();
		if (type >= NUM_INDUSTRYTYPES) throw std::runtime_error("bad industry type");
		return Run<Commands::BuildIndustry>(test, ArgTile(a), static_cast<IndustryType>(type), a.value("layout", 0U), true, a.value("seed", 1U));
	}
	/* The bank, with the buttons of the finance window. */
	if (name == "borrow") return Run<Commands::IncreaseLoan>(test, LoanCommand::Amount, Money{a.at("amount").get<int64_t>()});
	if (name == "repay") return Run<Commands::DecreaseLoan>(test, LoanCommand::Amount, Money{a.at("amount").get<int64_t>()});
	/* Replace one engine type by another at the next depot visit, as in the autoreplace window. when_old: only near its maximum age. */
	if (name == "replace_engine") {
		const GroupID group = a.contains("group") ? GroupID{a.at("group").get<uint16_t>()} : ALL_GROUP;
		return Run<Commands::SetAutoreplace>(test, group, EngineID{a.at("old").get<uint16_t>()}, a.contains("new") ? EngineID{a.at("new").get<uint16_t>()} : EngineID::Invalid(), a.value("when_old", false));
	}
	/* Put one train in a group; without "group" in a new one. */
	if (name == "group") {
		return Run<Commands::AddVehicleToGroup>(test, a.contains("group") ? GroupID{a.at("group").get<uint16_t>()} : NEW_GROUP, veh(), false, VehicleListIdentifier{});
	}
	if (name == "share_orders") return Run<Commands::CloneOrder>(test, CO_SHARE, veh(), veh("from"));
	/* Only the three settings of "renew vehicles when they get old". */
	if (name == "renew") {
		const std::string what = a.at("what").get<std::string>();
		if (what != "engine_renew" && what != "engine_renew_months" && what != "engine_renew_money") throw std::runtime_error("setting not allowed");
		return Run<Commands::ChangeCompanySetting>(test, "company." + what, a.at("value").get<int32_t>());
	}
	if (name == "convert") return Run<Commands::ConvertRail>(test, ArgTile(a, "end"), ArgTile(a), rt(), false);
	if (name == "to_depot") {
		return Run<Commands::SendVehicleToDepot>(test, veh(), DepotCommandFlags{DepotCommandFlag::DontCancel}, VehicleListIdentifier{});
	}
	/* A check-up at the nearest depot: the train drives on by itself, with the orders it has. */
	if (name == "check_up") {
		return Run<Commands::SendVehicleToDepot>(test, veh(), DepotCommandFlags{DepotCommandFlag::Service, DepotCommandFlag::DontCancel}, VehicleListIdentifier{});
	}
	if (name == "buy") {
		return Run<Commands::BuildVehicle>(test, ArgTile(a), EngineID{a.at("engine").get<uint16_t>()}, false,
				a.contains("cargo") ? static_cast<CargoType>(a.at("cargo").get<uint8_t>()) : INVALID_CARGO, ClientID::Invalid);
	}
	if (name == "clone") return Run<Commands::CloneVehicle>(test, ArgTile(a), veh(), a.value("share", true));
	if (name == "sell") return Run<Commands::SellVehicle>(test, veh(), true, false, ClientID::Invalid);
	if (name == "shorten") {
		/* Sell the last wagons of a train that stands in a depot, so that this many stay. */
		const Train *t = Train::GetIfValid(veh());
		if (t == nullptr || t->owner != _local_company || !t->IsFrontEngine()) throw std::runtime_error("no train of ours");
		uint keep = a.at("keep").get<uint8_t>(), cars = 0; const Train *first = nullptr;
		for (const Train *u = t; u != nullptr; u = u->GetNextUnit()) {
			if (u->IsWagon()) { if (++cars > keep && first == nullptr) first = u; } else if (first != nullptr) throw std::runtime_error("an engine behind the wagons");
		}
		if (keep == 0 || first == nullptr) throw std::runtime_error("nothing to take off");
		return Run<Commands::SellVehicle>(test, first->index, true, false, ClientID::Invalid);
	}
	if (name == "attach") return Run<Commands::MoveRailVehicle>(test, veh(), veh("to"), false);
	if (name == "start_stop") return Run<Commands::StartStopVehicle>(test, veh(), false);
	/* Turn the whole train round where it is. */
	if (name == "turn") return Run<Commands::ReverseTrainDirection>(test, veh(), false);
	/* Go on with another order of its list; a loading train leaves. */
	if (name == "skip_to") return Run<Commands::SkipToOrder>(test, veh(), static_cast<VehicleOrderID>(a.at("position").get<uint8_t>()));
	/* Pass one red signal, only when nothing at all holds the track up to the next one. */
	if (name == "pass_signal") {
		const Train *t = Train::GetIfValid(veh());
		if (t == nullptr || t->owner != _local_company || !t->IsFrontEngine()) throw std::runtime_error("no train of ours");
		if (!t->flags.Test(VehicleRailFlag::Stuck) || t->cur_speed != 0 || t->force_proceed != TFP_NONE) throw std::runtime_error("the train does not wait for a signal");
		if (TrackAhead ahead = LookBeforeTrain(t); ahead.held || !ahead.open) throw std::runtime_error("the track ahead is not free");
		return Run<Commands::ForceTrainProceed>(test, veh());
	}
	if (name == "order_station") {
		Order o;
		o.MakeGoToStation(StationID{a.at("station").get<uint16_t>()});
		o.SetNonStopType(OrderNonStopFlag::NonStop);
		o.SetStopLocation(OrderStopLocation::FarEnd);
		if (a.value("full_load", false)) o.SetLoadType(OrderLoadType::FullLoadAny);
		return Run<Commands::InsertOrder>(test, veh(), static_cast<VehicleOrderID>(a.at("position").get<uint8_t>()), o);
	}
	if (name == "order_load") {
		/* Wait for a full load at this station, or leave with what there is. Counts for all trains that share the orders. */
		const Vehicle *v = Vehicle::GetIfValid(veh());
		if (v == nullptr || v->owner != _local_company) throw std::runtime_error("no train of ours");
		VehicleOrderID n = 0;
		for (const Order &o : v->Orders()) {
			if (o.IsType(OT_GOTO_STATION) && o.GetDestination() == StationID{a.at("station").get<uint16_t>()}) {
				return Run<Commands::ModifyOrder>(test, veh(), n, MOF_LOAD, static_cast<uint16_t>(a.at("full").get<bool>() ? OrderLoadType::FullLoadAny : OrderLoadType::LoadIfPossible));
			}
			++n;
		}
		throw std::runtime_error("the train does not go there");
	}
	if (name == "timetable") {
		/* One order's wait or travel time in ticks; 0 clears it. */
		return Run<Commands::ChangeTimetable>(test, veh(), static_cast<VehicleOrderID>(a.at("position").get<uint8_t>()),
				a.at("what").get<std::string>() == "wait" ? MTF_WAIT_TIME : MTF_TRAVEL_TIME, a.at("ticks").get<uint16_t>());
	}
	if (name == "timetable_start") {
		return Run<Commands::SetTimetableStart>(test, veh(), a.value("all", false), TimerGameTick::counter + a.at("in").get<uint16_t>());
	}
	if (name == "order_service") {
		/* Visit this depot only when the train is due for service. */
		TileIndex t = ArgTile(a);
		if (!IsRailDepotTile(t) || !IsTileOwner(t, _local_company)) throw std::runtime_error("no depot of ours there");
		Order o;
		o.MakeGoToDepot(GetDepotIndex(t), OrderDepotTypeFlags{OrderDepotTypeFlag::PartOfOrders, OrderDepotTypeFlag::Service}, OrderNonStopFlag::NonStop);
		return Run<Commands::InsertOrder>(test, veh(), static_cast<VehicleOrderID>(a.at("position").get<uint8_t>()), o);
	}
	/* The depot visit in the orders: stop there every time, or only pass by for service. Counts for all trains that share the orders. */
	if (name == "order_depot") {
		return Run<Commands::ModifyOrder>(test, veh(), static_cast<VehicleOrderID>(a.at("position").get<uint8_t>()), MOF_DEPOT_ACTION, static_cast<uint16_t>(a.at("stop").get<bool>() ? OrderDepotAction::Stop : OrderDepotAction::Service));
	}
	/* Let one train go on with another of its orders. */
	if (name == "skip_order") return Run<Commands::SkipToOrder>(test, veh(), static_cast<VehicleOrderID>(a.at("position").get<uint8_t>()));
	if (name == "order_unbunch") {
		TileIndex t = ArgTile(a);
		if (!IsRailDepotTile(t) || !IsTileOwner(t, _local_company)) throw std::runtime_error("no depot of ours there");
		Order o;
		o.MakeGoToDepot(GetDepotIndex(t), OrderDepotTypeFlag::PartOfOrders, OrderNonStopFlag::NonStop, OrderDepotActionFlag::Unbunch);
		return Run<Commands::InsertOrder>(test, veh(), static_cast<VehicleOrderID>(a.at("position").get<uint8_t>()), o);
	}
	if (name == "order_delete_depot") {
		/* Only ever removes depot orders, never a station. */
		const Vehicle *v = Vehicle::GetIfValid(veh());
		VehicleOrderID n = static_cast<VehicleOrderID>(a.at("position").get<uint8_t>());
		if (v == nullptr || v->GetOrder(n) == nullptr || !v->GetOrder(n)->IsType(OT_GOTO_DEPOT)) throw std::runtime_error("not a depot order");
		return Run<Commands::DeleteOrder>(test, veh(), n);
	}
	throw std::runtime_error("unknown command");
}

static json BridgeStatus()
{
	/* As a network client the server decides which company we are in; _local_company may still hold the requested one. */
	CompanyID company = _local_company;
	if (_networking && !_network_server) {
		const NetworkClientInfo *ci = NetworkClientInfo::GetByClientID(_network_own_client_id);
		company = ci == nullptr ? COMPANY_SPECTATOR : ci->client_playas;
	}
	json out{{"ok", true}, {"in_game", _game_mode == GameMode::Normal}, {"networking", _networking}, {"server", _network_server},
			{"company", company.base()}, {"tick", TimerGameTick::counter}};
	if (_networking && !_network_server) {
		if (std::string peer = ClientNetworkGameSocketHandler::GetServerPeerName(); !peer.empty()) out["server_address"] = peer;
	}
	/* The public half of our key: a company or server host needs it to allow this client. */
	out["public_key"] = _settings_client.network.client_public_key;
	if (_game_mode != GameMode::Normal) return out;
	out["map"] = {Map::SizeX(), Map::SizeY()};
	out["year"] = TimerGameCalendar::year.base();
	if (const Company *c = Company::GetIfValid(_local_company); c != nullptr) {
		out["money"] = static_cast<int64_t>(c->money);
		out["railtypes"] = c->avail_railtypes.base();
		out["loan"] = static_cast<int64_t>(c->current_loan);
		out["max_loan"] = static_cast<int64_t>(c->GetMaxLoan());
		out["loan_interval"] = LOAN_INTERVAL;
		out["renew"] = {{"engine_renew", c->settings.engine_renew}, {"engine_renew_months", c->settings.engine_renew_months}, {"engine_renew_money", c->settings.engine_renew_money}};
	}
	auto ymd = TimerGameCalendar::ConvertDateToYMD(TimerGameCalendar::date);
	out["month"] = ymd.month + 1;
	out["day"] = ymd.day;
	out["date"] = TimerGameCalendar::date.base();
	out["paused"] = _pause_mode.Any();
	out["climate"] = to_underlying(_settings_game.game_creation.landscape);
	out["limits"] = {{"train_length", _settings_game.vehicle.max_train_length}, {"trains", _settings_game.vehicle.max_trains},
			{"station_spread", _settings_game.station.station_spread}, {"bridge_length", _settings_game.construction.max_bridge_length},
			{"breakdowns", to_underlying(_settings_game.difficulty.vehicle_breakdowns)}, {"inflation", _settings_game.economy.inflation},
			{"infrastructure_maintenance", _settings_game.economy.infrastructure_maintenance},
			{"freight_weight", _settings_game.vehicle.freight_trains}, {"slope", _settings_game.vehicle.train_slope_steepness},
			{"interest", _settings_game.difficulty.initial_interest}, {"realistic", to_underlying(_settings_game.vehicle.train_acceleration_model)},
			{"catchment", _settings_game.station.modified_catchment ? static_cast<int>(CA_TRAIN) : static_cast<int>(CA_UNMODIFIED)}};
	return out;
}

static json TileRow(TileIndex index)
{
	Tile t(index);
	auto [slope, z] = GetTileSlopeZ(index);
	return {t.type(), t.height(), t.m2(), t.m1(), t.m3(), t.m4(), t.m5(), to_underlying(slope), z};
}

/** Raw rows, as in BridgeTiles, of a list of tiles. */
static json BridgeTilesAt(const json &a)
{
	const json &list = a.at("list");
	if (list.size() > 4096) throw std::runtime_error("too many tiles");
	json rows = json::array();
	for (const json &t : list) rows.push_back(TileRow(ArgTile(json{{"tile", t}})));
	return {{"ok", true}, {"tiles", std::move(rows)}};
}

/** [own, rail type] of a list of tiles, or null where there is no rail. */
static json BridgeRailTypes(const json &a)
{
	json rows = json::array();
	for (const json &t : a.at("list")) {
		TileIndex tile = ArgTile(json{{"tile", t}});
		RailType rt = GetTileRailType(tile);
		if (rt == INVALID_RAILTYPE) rows.push_back(nullptr);
		else rows.push_back({GetTileOwner(tile) == _local_company, to_underlying(rt)});
	}
	return {{"ok", true}, {"types", std::move(rows)}};
}

/** Houses in a rectangle: [x, y, population, town, rating lost by removal, single tile] per tile. */
static json BridgeHouses(const json &a)
{
	uint x = a.at("x").get<uint>(), y = a.at("y").get<uint>(), w = a.at("w").get<uint>(), h = a.at("h").get<uint>();
	if (w > 256 || h > 256) throw std::runtime_error("bad rectangle");
	json rows = json::array();
	for (uint j = y; j < std::min(y + h, Map::SizeY()); j++) {
		for (uint i = x; i < std::min(x + w, Map::SizeX()); i++) {
			TileIndex t = TileXY(i, j);
			if (!IsTileType(t, TileType::House)) continue;
			const HouseSpec *hs = HouseSpec::Get(GetHouseType(t));
			rows.push_back({i, j, hs->population, Town::GetByTile(t)->index.base(), hs->remove_rating_decrease,
					hs->building_flags.Test(BuildingFlag::Size1x1)});
		}
	}
	return {{"ok", true}, {"houses", std::move(rows)}};
}

/** Cargo a town supplied last month: [cargo, produced, transported]. */
static json TownSupply(const Town *t)
{
	json rows = json::array();
	for (const auto &p : t->supplied) {
		if (IsValidCargoType(p.cargo)) rows.push_back({p.cargo, p.history[LAST_MONTH].production, p.history[LAST_MONTH].transported});
	}
	return rows;
}

/** Industries with last month's production and what they accept, as in the industry window. */
static json BridgeIndustries()
{
	json rows = json::array();
	for (const Industry *i : Industry::Iterate()) {
		json made = json::array(), takes = json::array();
		for (const auto &p : i->produced) {
			if (IsValidCargoType(p.cargo)) made.push_back({p.cargo, p.history[LAST_MONTH].production, p.history[LAST_MONTH].transported});
		}
		for (const auto &a : i->accepted) {
			if (IsValidCargoType(a.cargo)) takes.push_back(a.cargo);
		}
		/* What it makes from what it gets: 256 = as much as was delivered. */
		const IndustrySpec *spec = GetIndustrySpec(i->type);
		json turns = json::array();
		for (size_t in = 0; in < i->accepted.size(); in++) {
			for (size_t out = 0; out < i->produced.size(); out++) {
				if (!IsValidCargoType(i->accepted[in].cargo) || !IsValidCargoType(i->produced[out].cargo) || spec->input_cargo_multiplier[in][out] == 0) continue;
				turns.push_back({i->accepted[in].cargo, i->produced[out].cargo, spec->input_cargo_multiplier[in][out]});
			}
		}
		uint ours = 0, others = 0;
		for (const Station *st : i->stations_near) (st->owner == _local_company ? ours : others)++;
		rows.push_back({{"id", i->index.base()}, {"name", GetString(STR_INDUSTRY_NAME, i->index)}, {"type", i->type},
				{"tile", {TileX(i->location.tile), TileY(i->location.tile)}}, {"w", i->location.w}, {"h", i->location.h},
				{"produces", std::move(made)}, {"turns", std::move(turns)}, {"accepts", std::move(takes)}, {"own_stations", ours}, {"other_stations", others},
				{"processing", GetIndustrySpec(i->type)->life_type.Test(IndustryLifeType::Processing)}, {"platform", i->neutral_station != nullptr}});
	}
	return {{"ok", true}, {"industries", std::move(rows)}};
}

/** Industry types that a company can place itself, with their price: what the window "Fund new industry" shows. */
static json BridgeIndustryTypes()
{
	json rows = json::array();
	for (IndustryType it = 0; it < NUM_INDUSTRYTYPES; it++) {
		const IndustrySpec *spec = GetIndustrySpec(it);
		if (!spec->enabled || spec->layouts.empty()) continue;
		if (spec->IsRawIndustry() && _settings_game.construction.raw_industry_construction != 1) continue;
		json takes = json::array(), makes = json::array(), sizes = json::array();
		for (CargoType c : spec->accepts_cargo) if (IsValidCargoType(c)) takes.push_back(c);
		for (size_t n = 0; n < spec->produced_cargo.size(); n++) if (IsValidCargoType(spec->produced_cargo[n])) makes.push_back({spec->produced_cargo[n], spec->production_rate[n]});
		for (const auto &layout : spec->layouts) {
			int w = 0, h = 0;
			for (const auto &t : layout) { w = std::max<int>(w, t.ti.x + 1); h = std::max<int>(h, t.ti.y + 1); }
			sizes.push_back({w, h});
		}
		rows.push_back({{"type", it}, {"name", GetString(spec->name)}, {"cost", static_cast<int64_t>(spec->GetConstructionCost())}, {"raw", spec->IsRawIndustry()},
				{"accepts", std::move(takes)}, {"produces", std::move(makes)}, {"layouts", std::move(sizes)}});
	}
	return {{"ok", true}, {"types", std::move(rows)}};
}

/** Cargo types with their payment: the numbers behind the cargo payment graph. */
static json BridgeCargos()
{
	json rows = json::array();
	for (const CargoSpec *cs : CargoSpec::Iterate()) {
		rows.push_back({{"id", cs->Index()}, {"name", GetString(cs->name)}, {"label", cs->label.AsString()}, {"payment", static_cast<int64_t>(cs->current_payment)},
				{"days", {cs->transit_periods[0], cs->transit_periods[1]}}, {"weight", cs->weight}, {"freight", cs->is_freight},
				{"town", cs->town_production_effect != TownProductionEffect::None && cs->town_production_effect != TownProductionEffect::Invalid}});
	}
	return {{"ok", true}, {"cargos", std::move(rows)}};
}

/** What a station rectangle would accept (in eighths) and which industries it would serve. With "join": together with that station. */
static json BridgeCatchment(const json &a)
{
	json rows = json::array();
	if (a.at("list").size() > 256) throw std::runtime_error("too many areas");
	int radius = _settings_game.station.modified_catchment ? CA_TRAIN : CA_UNMODIFIED;
	const Station *with = a.contains("join") ? Station::GetIfValid(StationID{a.at("join").get<uint16_t>()}) : nullptr;
	for (const json &area : a.at("list")) {
		TileIndex tile = ArgTile(json{{"tile", {area.at(0), area.at(1)}}});
		int w = area.at(2).get<uint8_t>(), h = area.at(3).get<uint8_t>();
		if (TileX(tile) + w >= Map::SizeX() || TileY(tile) + h >= Map::SizeY()) throw std::runtime_error("area outside map");
		CargoArray acceptance = GetAcceptanceAroundTiles(tile, w, h, radius).first;
		if (with != nullptr) {
			/* A station counts every house in its reach once, however many of its pieces reach it. */
			TileArea reach = TileArea(tile, w, h).Expand(radius);
			CargoTypes always{};
			for (TileIndex t : with->catchment_tiles) if (!reach.Contains(t)) AddAcceptedCargo(t, acceptance, always);
		}
		json takes = json::object(), ids = json::array();
		for (const CargoSpec *cs : CargoSpec::Iterate()) {
			if (uint n = acceptance[cs->Index()]; n > 0) takes[fmt::format("{}", to_underlying(cs->Index()))] = n;
		}
		TileArea around = TileArea(tile, w, h).Expand(radius);
		std::set<uint> found;
		for (TileIndex t : around) if (IsTileType(t, TileType::Industry)) found.insert(GetIndustryIndex(t).base());
		for (uint id : found) ids.push_back(id);
		rows.push_back({{"accepts", std::move(takes)}, {"industries", std::move(ids)}});
	}
	return {{"ok", true}, {"areas", std::move(rows)}};
}

/** Bridge types that can be built now: [id, speed, shortest, longest span, price factor]. */
static json BridgeBridges()
{
	json rows = json::array();
	for (BridgeType b = 0; b < MAX_BRIDGES; b++) {
		const BridgeSpec *s = GetBridgeSpec(b);
		if (s->avail_year > TimerGameCalendar::year) continue;
		rows.push_back({b, s->speed, s->min_length, std::min<uint>(s->max_length, _settings_game.construction.max_bridge_length), s->price});
	}
	return {{"ok", true}, {"bridges", std::move(rows)}};
}

/** Money of our company per year (this year first), and the public figures of every company. */
static json BridgeCompanies()
{
	json rows = json::array(), years = json::array(), delivered = json::array();
	for (const Company *c : Company::Iterate()) {
		uint trains = 0;
		for (const Vehicle *v : Vehicle::Iterate()) if (v->owner == c->index && v->IsPrimaryVehicle()) trains++;
		rows.push_back({{"id", c->index.base()}, {"ours", c->index == _local_company}, {"vehicles", trains},
				{"value", static_cast<int64_t>(CalculateCompanyValue(c))}, {"rail", c->infrastructure.GetRailTotal()}});
	}
	if (const Company *c = Company::GetIfValid(_local_company); c != nullptr) {
		static const char * const names[] = {"construction", "new_vehicles", "train_running", "road_running", "aircraft_running", "ship_running",
				"property", "train_income", "road_income", "aircraft_income", "ship_income", "interest", "other"};
		for (const Expenses &e : c->yearly_expenses) {
			json year = json::object();
			for (size_t i = 0; i < std::size(names); i++) year[names[i]] = -static_cast<int64_t>(e[static_cast<ExpensesType>(i)]); // the game books income as a negative cost
			years.push_back(std::move(year));
		}
		delivered.push_back(static_cast<int64_t>(c->cur_economy.delivered_cargo.GetSum<OverflowSafeInt64>())); // units, this quarter first
		for (size_t i = 0; i < std::min<size_t>(4, c->num_valid_stat_ent); i++) delivered.push_back(static_cast<int64_t>(c->old_economy[i].delivered_cargo.GetSum<OverflowSafeInt64>()));
	}
	return {{"ok", true}, {"companies", std::move(rows)}, {"years", std::move(years)}, {"delivered", std::move(delivered)}};
}

static json BridgeTowns()
{
	json rows = json::array();
	for (const Town *t : Town::Iterate()) {
		rows.push_back({{"id", t->index.base()}, {"name", GetString(STR_TOWN_NAME, t->index)}, {"population", t->cache.population},
				{"tile", {TileX(t->xy), TileY(t->xy)}}, {"rating", Company::IsValidID(_local_company) ? t->ratings[_local_company] : 0}, {"fund_months", t->fund_buildings_months}, {"growth_rate", t->growth_rate},
				{"statue", Company::IsValidID(_local_company) && t->statues.Test(_local_company)}, {"supply", TownSupply(t)}});
	}
	return {{"ok", true}, {"towns", std::move(rows)}};
}

/** Raw tiles of a rectangle: [type byte, height, m2, m1, m3, m4, m5, slope, z] per tile. */
static json BridgeTiles(const json &a)
{
	uint x = a.at("x").get<uint>(), y = a.at("y").get<uint>(), w = a.at("w").get<uint>(), h = a.at("h").get<uint>();
	if (w == 0 || h == 0 || x >= Map::SizeX() || y >= Map::SizeY() || w > Map::SizeX() - x || h > Map::SizeY() - y || w * h > 65536) {
		throw std::runtime_error("bad rectangle");
	}
	json rows = json::array();
	for (uint j = y; j < y + h; j++) {
		for (uint i = x; i < x + w; i++) {
			Tile t(TileXY(i, j));
			auto [slope, z] = GetTileSlopeZ(TileXY(i, j));
			rows.push_back({t.type(), t.height(), t.m2(), t.m1(), t.m3(), t.m4(), t.m5(), to_underlying(slope), z});
		}
	}
	return {{"ok", true}, {"tiles", std::move(rows)}};
}

static json BridgeVehicles()
{
	json rows = json::array();
	for (const Vehicle *v : Vehicle::Iterate()) {
		if (v->owner != _local_company || v->type != VehicleType::Train || v->Previous() != nullptr) continue;
		uint length = 0, load = 0, room = 0;
		for (const Vehicle *u = v; u != nullptr; u = u->Next()) {
			length++;
			load += u->cargo.StoredCount();
			room += u->cargo_cap;
		}
		json units = json::array(); // [engine type, cargo, capacity] of every vehicle that is bought by itself
		for (const Train *u = Train::From(v); u != nullptr; u = u->GetNextUnit()) {
			units.push_back({u->engine_type.base(), to_underlying(u->cargo_type), u->cargo_cap});
		}
		json stops = json::array();
		for (const Order &o : v->Orders()) if (o.IsType(OT_GOTO_STATION)) stops.push_back(o.GetDestination().base());
		rows.push_back({{"id", v->index.base()}, {"tile", {TileX(v->tile), TileY(v->tile)}}, {"stops", std::move(stops)}, {"engine", v->engine_type.base()},
				{"primary", v->IsPrimaryVehicle()}, {"parts", length}, {"units", std::move(units)}, {"group", v->group_id.base()}, {"in_depot", v->IsStoppedInDepot()}, {"to_depot", v->current_order.IsType(OT_GOTO_DEPOT)}, {"stopped", v->vehstatus.Test(VehState::Stopped)},
				{"crashed", v->vehstatus.Test(VehState::Crashed)}, {"speed", v->cur_speed}, {"orders", v->GetNumOrders()},
				{"last_station", v->last_station_visited.base()}, {"loading", v->current_order.IsType(OT_LOADING)}, {"late", v->lateness_counter}, {"timetabled", v->vehicle_flags.Test(VehicleFlag::TimetableStarted)}, {"order", v->cur_real_order_index}, {"shared", v->FirstShared()->index.base()}, {"profit", static_cast<int64_t>(v->GetDisplayProfitThisYear())},
				{"profit_last", static_cast<int64_t>(v->GetDisplayProfitLastYear())}, {"load", load}, {"room", room}, {"value", static_cast<int64_t>(v->value)},
				{"age", v->age.base()}, {"max_age", v->max_age.base()}, {"reliability", v->reliability * 100 / 65536}, {"breakdowns", v->breakdowns_since_last_service}, {"lost", v->vehicle_flags.Test(VehicleFlag::PathfinderLost)},
				{"running", static_cast<int64_t>(v->GetDisplayRunningCost())}, {"length", Train::From(v)->gcache.cached_total_length}});
	}
	return {{"ok", true}, {"vehicles", std::move(rows)}};
}

/** For trains that stand still: why, and who holds the track before and behind them. */
static json BridgeTraffic(const json &a)
{
	json rows = json::array();
	if (a.at("list").size() > 256) throw std::runtime_error("too many trains");
	auto look = [](const TrackAhead &t) { return json{{"by", t.by}, {"ends", t.ends}, {"open", t.open}, {"held", t.held}, {"tiles", t.tiles}}; };
	for (const json &id : a.at("list")) {
		const Train *v = Train::GetIfValid(VehicleID{id.get<uint32_t>()});
		if (v == nullptr || v->owner != _local_company || !v->IsFrontEngine()) continue;
		json row{{"id", v->index.base()}, {"stuck", v->flags.Test(VehicleRailFlag::Stuck)}, {"wait", v->wait_counter}, {"broken", v->breakdown_ctr != 0},
				{"speed", v->cur_speed}, {"depot", v->IsInDepot()}, {"loading", v->current_order.IsType(OT_LOADING)}};
		if (!v->vehstatus.Test(VehState::Crashed) && !v->IsInDepot()) {
			json tiles = json::array();
			for (const Vehicle *u = v; u != nullptr; u = u->Next()) {
				json at{TileX(u->tile), TileY(u->tile)};
				if (tiles.empty() || tiles.back() != at) tiles.push_back(std::move(at));
			}
			row["tiles"] = std::move(tiles);
			row["ahead"] = look(LookBeforeTrain(v));
			const Train *back = v->GetMovingBack();
			row["behind"] = look(LookAhead(v, back->tile, ReverseTrackdir(back->GetVehicleTrackdir())));
		}
		rows.push_back(std::move(row));
	}
	return {{"ok", true}, {"traffic", std::move(rows)}};
}

/** Engines and wagons for sale; with "all" also those that are no longer, or not yet, sold to us. */
static json BridgeEngines(const json &a)
{
	json rows = json::array();
	for (const Engine *e : Engine::IterateType(VehicleType::Train)) {
		if (!e->company_avail.Test(_local_company) && !(a.value("all", false) && e->IsEnabled())) continue;
		const RailVehicleInfo &rvi = e->VehInfo<RailVehicleInfo>();
		rows.push_back({{"id", e->index.base()}, {"name", GetString(STR_ENGINE_NAME, PackEngineNameDParam(e->index, EngineNameContext::PurchaseList))},
				{"wagon", rvi.railveh_type == RailVehicleType::Wagon}, {"for_sale", e->company_avail.Test(_local_company)}, {"railtypes", rvi.railtypes.base()}, {"cargo", to_underlying(e->GetDefaultCargoType())},
				{"speed", e->GetDisplayMaxSpeed()}, {"capacity", e->GetDisplayDefaultCapacity()}, {"cost", static_cast<int64_t>(e->GetCost())},
				{"power", rvi.railveh_type == RailVehicleType::Wagon ? 0 : e->GetPower()}, {"running", static_cast<int64_t>(e->GetRunningCost())}, {"weight", e->GetDisplayWeight()},
				{"tractive", rvi.railveh_type == RailVehicleType::Wagon ? 0 : e->GetDisplayMaxTractiveEffort()}, {"reliability", e->reliability * 100 / 65536},
				{"life", e->GetLifeLengthInDays().base()}, {"dual", rvi.railveh_type == RailVehicleType::Multihead}, {"length", 8 - rvi.shorten_factor},
				{"refit", e->info.refit_mask.base()}});
	}
	return {{"ok", true}, {"engines", std::move(rows)}};
}

/** A station as the bot sees it. */
struct StationParts {
	TileArea body;              ///< The largest block of platforms; of equal ones the block with the sign.
	json feet = json::array();  ///< Joined tiles away from the body: single ones, and the two corners of every other block.
	json parts = json::array(); ///< Other blocks of platforms, which have tracks of their own: [x, y, w, h].
};

static StationParts StationBody(const Station *st)
{
	StationParts out;
	std::set<TileIndex> todo;
	for (TileIndex t : st->train_station) {
		if (st->TileBelongsToRailStation(t)) todo.insert(t);
	}
	std::vector<std::pair<TileArea, size_t>> blocks;
	while (!todo.empty()) {
		TileArea area;
		size_t tiles = 0;
		std::vector<TileIndex> open{*todo.begin()};
		todo.erase(todo.begin());
		while (!open.empty()) {
			TileIndex t = open.back();
			open.pop_back();
			area.Add(t);
			tiles++;
			for (DiagDirection d = DiagDirection::Begin; d < DiagDirection::End; d++) {
				TileIndex n = TileAddByDiagDir(t, d);
				if (todo.erase(n) != 0) open.push_back(n);
			}
		}
		blocks.emplace_back(area, tiles);
	}
	if (blocks.empty()) {
		out.body = st->train_station;
		return out;
	}
	size_t best = 0;
	for (size_t i = 1; i < blocks.size(); i++) {
		if (blocks[i].second > blocks[best].second || (blocks[i].second == blocks[best].second && blocks[i].first.Contains(st->xy))) best = i;
	}
	out.body = blocks[best].first;
	for (size_t i = 0; i < blocks.size(); i++) {
		if (i == best) continue;
		const TileArea &a = blocks[i].first;
		out.feet.push_back({TileX(a.tile), TileY(a.tile)});
		if (blocks[i].second == 1) continue;
		out.feet.push_back({TileX(a.tile) + a.w - 1, TileY(a.tile) + a.h - 1});
		out.parts.push_back({TileX(a.tile), TileY(a.tile), a.w, a.h});
	}
	return out;
}

static json BridgeStations()
{
	json rows = json::array();
	for (const Station *st : Station::Iterate()) {
		if (st->owner != _local_company) continue;
		json goods = json::array(); // [cargo, waiting, rating in percent, accepted]
		for (const CargoSpec *cs : CargoSpec::Iterate()) {
			CargoType c = cs->Index();
			const GoodsEntry &ge = st->goods[c];
			bool accepted = ge.status.Test(GoodsEntry::State::Acceptance);
			if (ge.HasRating() || accepted) goods.push_back({c, ge.HasData() ? ge.TotalCount() : 0, ge.HasRating() ? ge.rating * 100 / 255 : 0, accepted});
		}
		auto [body, feet, parts] = StationBody(st);
		rows.push_back({{"id", st->index.base()}, {"name", GetString(STR_STATION_NAME, st->index)},
				{"tile", {TileX(body.tile), TileY(body.tile)}}, {"w", body.w}, {"h", body.h}, {"feet", std::move(feet)}, {"parts", std::move(parts)}, {"cargo", std::move(goods)}});
	}
	return {{"ok", true}, {"stations", std::move(rows)}};
}

static json BridgeHandle(const json &req, bool viewer)
{
	const std::string op = req.at("op").get<std::string>();
	if (op == "status") return BridgeStatus();
	if (_game_mode != GameMode::Normal) return {{"ok", false}, {"error", "not in a game"}};
	if (std::optional<json> view = LinkView(op, req); view.has_value()) return std::move(*view);
	if (op == "tiles") return BridgeTiles(req);
	if (op == "tiles_at") return BridgeTilesAt(req);
	if (op == "railtypes") return BridgeRailTypes(req);
	if (op == "houses") return BridgeHouses(req);
	if (op == "towns") return BridgeTowns();
	if (op == "industries") return BridgeIndustries();
	if (op == "industry_types") return BridgeIndustryTypes();
	if (op == "cargos") return BridgeCargos();
	if (op == "catchment") return BridgeCatchment(req);
	if (op == "bridges") return BridgeBridges();
	if (op == "companies") return BridgeCompanies();
	if (op == "vehicles") return BridgeVehicles();
	if (op == "traffic") return BridgeTraffic(req);
	if (op == "stations") return BridgeStations();
	if (viewer) return {{"ok", false}, {"error", "this connection may only look"}};
	if (!Company::IsValidID(_local_company)) return {{"ok", false}, {"error", "not in a company"}};
	if (op == "engines") return BridgeEngines(req);
	if (op == "cmd") return DoCommandRequest(req.at("name").get<std::string>(), req.at("args"), req.value("test", true));
	/* Many dry runs in one round trip. */
	if (op == "test_many") {
		json res = json::array();
		for (const json &c : req.at("cmds")) res.push_back(DoCommandRequest(c.at("name").get<std::string>(), c.at("args"), true));
		return {{"ok", true}, {"results", std::move(res)}};
	}
	/* A small batch of real commands; stays below the server's default queue of 16 per client. */
	if (op == "post_many") {
		if (req.at("cmds").size() > 12) throw std::runtime_error("batch too large");
		json res = json::array();
		for (const json &c : req.at("cmds")) res.push_back(DoCommandRequest(c.at("name").get<std::string>(), c.at("args"), false));
		return {{"ok", true}, {"results", std::move(res)}};
	}
	throw std::runtime_error("unknown op");
}

static void BridgeStart()
{
	const char *port = std::getenv("OTTD_BRIDGE_PORT");
	const char *token = std::getenv("OTTD_BRIDGE_TOKEN");
	uint port_number = 0;
	if (port != nullptr) std::from_chars(port, port + std::string_view(port).size(), port_number);
	_bridge_off = true;
	if (port_number < 1024 || port_number > 65535 || token == nullptr || std::string_view(token).size() < 16) return;
	_bridge_token = token;

#ifdef _WIN32
	WSADATA wsa;
	if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) return;
#endif
	SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
	if (s == INVALID_SOCKET) return;
	sockaddr_in addr{};
	addr.sin_family = AF_INET;
	addr.sin_port = htons(static_cast<uint16_t>(port_number));
	addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
	int on = 1;
#ifdef _WIN32
	setsockopt(s, SOL_SOCKET, SO_EXCLUSIVEADDRUSE, reinterpret_cast<const char *>(&on), sizeof(on));
#else
	/* Only lets a restarted client use the port again at once. A port that is in use stays refused. */
	setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &on, sizeof(on));
#endif
	if (bind(s, reinterpret_cast<sockaddr *>(&addr), sizeof(addr)) != 0 || listen(s, 4) != 0 || !SetNonBlocking(s)) {
		closesocket(s);
		return;
	}
	_bridge_listen = s;
	_bridge_off = false;
}

/**
 * Server password from the file named by OTTD_ENV_FILE, so it never appears on a command line.
 * @return The value of OTTD_SERVER_PASSWORD, or empty.
 */
std::string BridgeServerPassword()
{
	static constexpr std::string_view KEY = "OTTD_SERVER_PASSWORD=";
	const char *path = std::getenv("OTTD_ENV_FILE");
	if (path == nullptr) return {};
	std::ifstream file(path);
	for (std::string line; std::getline(file, line);) {
		if (!line.starts_with(KEY)) continue;
		line.erase(0, KEY.size());
		while (!line.empty() && (line.back() == '\r' || line.back() == ' ')) line.pop_back();
		if (line.size() >= 2 && line.front() == '"' && line.back() == '"') line = line.substr(1, line.size() - 2);
		return line;
	}
	return {};
}

/** Handle what one connected program sent, at most one request. */
static void BridgeServe(BridgeClient &c)
{
	char buf[16384];
	for (;;) {
		auto n = recv(c.sock, buf, sizeof(buf), 0);
		if (n > 0) {
			c.in.append(buf, n);
			if (c.in.size() > MAX_REQUEST) return BridgeDrop(c);
			continue;
		}
		if (n == 0 || !NetworkError::GetLast().WouldBlock()) return BridgeDrop(c);
		break;
	}

	/* One request per loop keeps us well below the server's command rate limit. */
	size_t eol = c.in.find('\n');
	if (eol == std::string::npos) return;

	json reply;
	try {
		json req = json::parse(std::string_view(c.in).substr(0, eol));
		if (!c.authed) {
			if (req.value("token", std::string{}) != _bridge_token) return BridgeDrop(c);
			c.viewer = req.value("view", false);
			/* One program at a time may give commands; the next one gets its answer when that one has left. */
			if (!c.viewer && std::ranges::any_of(_bridge_clients, [](const BridgeClient &o) { return o.authed && !o.viewer; })) return;
			c.authed = true;
			reply = {{"ok", true}};
		} else {
			reply = BridgeHandle(req, c.viewer);
		}
	} catch (const std::exception &e) {
		if (!c.authed) return BridgeDrop(c);
		reply = {{"ok", false}, {"error", e.what()}};
	}
	c.in.erase(0, eol + 1);
	BridgeSend(c, reply);
}

void BridgeLoop()
{
	static bool started = false;
	if (!started) {
		started = true;
		BridgeStart();
	}
	if (_bridge_off) return;

	while (_bridge_clients.size() < MAX_LINKS) {
		SOCKET s = accept(_bridge_listen, nullptr, nullptr);
		if (s == INVALID_SOCKET) break;
		if (SetNonBlocking(s)) {
			_bridge_clients.push_back({.sock = s});
		} else {
			closesocket(s);
		}
	}
	for (BridgeClient &c : _bridge_clients) BridgeServe(c);
	std::erase_if(_bridge_clients, [](const BridgeClient &c) { return c.sock == INVALID_SOCKET; });
}
