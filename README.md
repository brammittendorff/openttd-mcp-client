# OpenTTD train bot

A standalone bot that runs a train company in **OpenTTD 16.0** by itself, with a live map in your browser. For Windows, Linux and macOS.
It needs no AI. If you want, an AI assistant such as Claude can look at your game through the included MCP server.

> **Experimental.** The bot spends your company's money. Try it on a server of your own first, and always look at a dry run
> before you use `--build`.

- **Bot:** looks at the state of the game, chooses freight and passenger lines that pay, builds them, buys the trains and keeps growing. It joins a multiplayer
  server as its own invisible client, in your company. Every action is a normal game command, checked by the server.
- **Live map:** a local web page with your trains, companies and what the bot is doing.
- **MCP server (optional):** lets an AI assistant such as Claude read the running game. It cannot change anything, and the bot does not use it.

Only use the bot on servers where the owner and the other players are fine with it.

## Install

Nothing has to be installed first: Python, the game client and its graphics are in the download.

| System | File |
|---|---|
| Windows 10 or 11, 64-bit | `openttd-trainbot-win64.zip` |
| Linux, x64, glibc 2.35 or newer (Ubuntu 22.04, Debian 12) | `openttd-trainbot-linux-x64.tar.gz` |
| macOS 14 or newer on Apple Silicon | `openttd-trainbot-macos-arm64.tar.gz` |

There is no download for a Mac with an Intel processor: a library the bot needs (numba) is no longer made for it.
A release has the Linux and macOS files only when their test passed. Version 0.1.0 has only the Windows file;
Linux and macOS files come with version 0.2.0 and later. If the file for your system is missing, you can build it yourself, see below.

Releases are early test versions, marked *Pre-release* on the releases page.

### Windows

1. Download `openttd-trainbot-win64.zip` from the [releases page](https://github.com/brammittendorff/openttd-mcp-client/releases).
2. Unpack it in a folder of your own, for example `C:\Games`. Do not run it from inside the zip.
3. Copy `.env.example` to `.env` and fill it in with Notepad.
4. Go on with [Use](#use).

The programs are not signed, so Windows may ask whether you trust them. A virus scanner may also flag them, because the live
map and the MCP server read the memory of your running game. They only read it and never write to it. If you do not want to
trust a download, build it yourself. The release lists the SHA-256 of every file in `SHA256SUMS.txt`.

### Linux and macOS

```sh
tar -xzf openttd-trainbot-linux-x64.tar.gz     # on a Mac: openttd-trainbot-macos-arm64.tar.gz
cd openttd-trainbot
cp .env.example .env                           # then fill it in
```

Go on with [Use](#use). Wherever this guide says `bot.cmd`, `start.cmd`, `stop.cmd` or `map.cmd`, type `./bot.sh`, `./start.sh`, `./stop.sh` or
`./map.sh`, and read `data\STOP` as `data/STOP`.

**macOS and Gatekeeper.** The programs are not signed by an Apple developer account and not checked by Apple. A file from a web browser gets a
quarantine mark, and macOS then refuses the programs in it. Compare the download with `SHA256SUMS.txt` first (`shasum -a 256 FILE`). If it is right and you
trust it, remove the mark from this one download before you unpack it:

```sh
xattr -d com.apple.quarantine openttd-trainbot-macos-arm64.tar.gz
```

Leave the security settings of your Mac as they are; nothing here needs them changed. If you do not want to trust a download, build it yourself.

### Build it yourself

You need Windows x64, Python 3.13, Git, Visual Studio Build Tools (C++ with CMake) and [vcpkg](https://github.com/microsoft/vcpkg).

```powershell
pip install -r requirements.txt
client\build.ps1 -Vcpkg C:\vcpkg          # downloads the official source, applies our patch and builds it
client\graphics.ps1                       # free OpenGFX graphics; the game does not start without any
copy .env.example .env                    # then fill it in
.\package.ps1                             # optional: makes the same zip as the download
```

On Linux or macOS you need Python 3.13, Git, a C++20 compiler (GCC 12 or Xcode's command line tools), CMake, Ninja, curl, unzip, pkg-config and vcpkg:

```sh
python3.13 -m venv .venv && .venv/bin/pip install -r requirements.txt
client/build.sh ~/vcpkg                        # also gets the graphics
cp .env.example .env                           # then fill it in
python3.13 package.py                          # optional: makes the same archive as the download
```

If Windows refuses to run `.ps1` files, put `powershell -ExecutionPolicy Bypass -File` in front of them.

## Settings

Everything is in `.env`, which stays on your PC. See `.env.example` for all options.

| Setting | Meaning |
|---|---|
| `OTTD_SERVER` | Numeric address and port, for example `192.168.1.10:3979` |
| `OTTD_COMPANY` | Company number as shown in the game |
| `OTTD_SERVER_PASSWORD` | Server password. The client reads it from `.env`, so it is not on a command line |
| `OTTD_IDENTITY_FILE` | Optional `secrets.cfg` of a player the company already allows |

OpenTTD 16.0 has **no company passwords**. A company has a list of allowed players instead. The bot gets its own key in
`data\client\secrets.cfg` and keeps it, so it has to be allowed only once. Do one of these:

- someone in the company allows the bot in the game's list of players, or
- the server host types the `authorized_key add ...` command that `bot.cmd status` shows, or
- point `OTTD_IDENTITY_FILE` at the `secrets.cfg` of a player who is already allowed.

Then restart the bot. A `secrets.cfg` is a private key: never share it.

## Use

Open a terminal in the folder with `start.cmd` and type:

```powershell
.\start.cmd                  # joins the server; builds nothing
.\bot.cmd status             # is it in the right company?
.\bot.cmd play               # what would the bot do, and what does it cost? Changes nothing
.\bot.cmd play --build       # does it, and keeps growing. Ctrl+C stops it
.\stop.cmd                   # takes the bot out of the game; your trains keep running
```

`play` is the main way to use the bot. It works in an old and in a new game; see [How play decides](#how-play-decides).
`play --build` may borrow up to the maximum loan for a company without steady income.

To choose a passenger line between two towns yourself:

```powershell
.\bot.cmd towns
.\bot.cmd add "Town A" "Town B" 6
.\bot.cmd run                # plans and prices only
.\bot.cmd run --build        # builds, spending company money
```

- Create the file `data\STOP` to halt building at once; delete it to allow building again.
- The bot never spends below `BOT_RESERVE` and refuses to work on another server or in another company than `.env` says.
- It never joins other lines or makes level crossings. To make a station reach more people it may remove up to two houses.

### Keep it running

`bot.cmd watch` starts the bot and keeps it in the game. After a crash, a lost connection or a restart of the
server it starts the client again, first after 10 seconds and then with longer pauses, up to 10 minutes.

- To start it when you sign in to Windows: `autostart.cmd`. To undo that: `autostart.cmd -Remove`. On Linux and macOS: `./autostart.sh` and
  `./autostart.sh --remove`. That is a systemd user service or a launch agent, for your own account only.
- It gives up when the server kicked or banned the bot, refused the password, or the company does not allow it. It says why,
  and stays off, also after a restart of the PC, until you use `bot.cmd watch --again`.
- `stop.cmd` stops the bot and the keeper. `data\STOP` makes the keeper do nothing until the file is gone.
- What it did is in `data\watch.log`.

`bot.cmd play --build` comes back by itself too, with the same rules, and goes on with the line it was building. When the server
is full it asks again every 10 minutes. After a kick or a ban it stops and says why.

`bot.cmd upkeep` reports trains that stand still, crashed, look lost or earn very little. It compares with earlier
looks, so the first one cannot tell much. With `--fix` it starts trains that stood stopped for `BOT_STOPPED_DAYS`, at most once per
train per game year: stop it again and it stays stopped. It leaves trains without full orders alone, and starts nothing when a
large part of the company stands still. Set `BOT_UPKEEP=1` to let `watch` do this by itself. Upkeep never sells, removes or buys.

**Live map:** run `map.cmd`, then open <http://127.0.0.1:8765>. The menu on the right has **Overview**, **Trains** (click one to follow it), **Lines**,
**Stations**, **Problems**, **Companies**, **Build** and **Log**. What the bot says is read from `data/play.log` and `data/*.out`, so send the output of
`bot.cmd play --build` to `data/play.log` to see it there. You can start and stop the bot and build town lines on this page:

1. **Start bot.** The page shows whether the bot is in your company. If the company does not allow it yet, the page shows the
   exact command for the server host. Then press **Restart bot**.
2. **Plan a line**, under **Build**. Type two towns or pick them on the map, choose the number of trains and press **Check price**. This builds
   nothing. It shows the cost, the distance and the people near the stations.
3. **Build for £...** builds that one line. Your lines are listed with their state, and the reason when one fails.
4. **Emergency stop** halts all building and spending at once (it creates `data\STOP`). Trains keep running.
   **Allow building again** removes the file. A line that was stopped halfway stays in the game: check it there.

A build goes on when you close the page or the `map.cmd` window. The page only works on this PC, and only the page itself can press its
buttons. Without `OTTD_SERVER` in `.env` it is a plain map without buttons.

**MCP server:** add this to your MCP client, with your own folder. If you built it yourself, use `python` as the command.

```json
{"mcpServers": {"openttd": {"command": "C:\\Games\\openttd-trainbot\\python\\python.exe", "args": ["C:\\Games\\openttd-trainbot\\trainbot\\server.py"]}}}
```

On Linux and macOS the command is `/your/folder/openttd-trainbot/run.sh` with `server.py` as its only argument.

**What they look at.** On Windows the MCP server and live map read the memory of your own running game, the official **16.0 win64** one; any other build is
refused. On Linux and macOS they ask the bot's game client, so the bot has to be started; "you" is then the bot's company. That connection can only look:
the client refuses commands on it, and it works while the bot is building. Set `OTTD_VIEW=bot` in `.env` to use this way on Windows too.

## How play decides

The bot reads year, engines, prices, money, loan, towns, industries, other companies and server limits from the game and picks the line that
gives the best return for that money. It prefers coal; without a good coal line it takes the best other freight line and says why. A company
without steady income first takes the maximum loan and builds the lines (up to three at once) that together earn most for that money. It keeps a
reserve for running costs and interest, and repays once a full year has brought steady income. An older company with income or wealth does not borrow. Interrupted? Run the same command again: it finishes the line. With `--once` it stops as soon as the first trains run.
`BOT_RAILTYPE`, `BOT_RESERVE` and `BOT_LINE_BUDGET` may stay empty in `.env`; the bot then decides. After that it keeps going without a fixed number of lines: whenever there is spare cash it adds trains where cargo waits, or builds the next line.

**Stations without room.** When there is no land for platforms beside a busy factory, the station stands farther away and gets one joined tile beside
it. A town whose houses changed may stop taking goods; then the station there also gets one more tile, after planting trees when the council refuses.
The bot never pays a council. When nothing helps, the trains of that line rest in a depot and the factory may get a line to another town, after half a year at the latest. After a year those trains go to another line with the same cargo, or are sold when no line needs them and they are empty. A line whose
trains are not paid for more than two round trips gets no more trains.

**Renewal** (`trainbot/renewal.py`) is the plug-in of the growth loop that keeps the trains modern. Only one system replaces trains: the game itself.
The bot leaves the company setting "autorenew vehicle when it gets old" on and sets it to six months before the maximum age, with the cash reserve as the money it must leave.
The game then buys the same engine again during a normal service visit, in one command that keeps orders and cargo. So the train never stands still, and
it goes on when the bot is not running. A second system that stops trains to renew them would get in its way: the game gives a renewed train a new
number, and the bot would lose track of it.

The bot adds the choices the game cannot make. It names a follower for an engine that is no longer sold, and lets the game swap engines or wagons of one line
for better ones when that pays back. Only to make trains longer, it stops them in their depot, a third of the line at most; one that is left there
is started again after a few days and reported in the log.

`OTTD_LONGER=0` in `.env` stops the bot from making the platforms of running lines longer, `OTTD_ELECTRIC=0` from putting them under the wire. Trains are sold as
too many only when the others can take all that is made, every rating of the line is 75% or more, no train load waits and none was bought within a year.

Rails: for electric rail the track goes first, the old trains keep running on it. For monorail and maglev all trains of all lines that share the rails
first gather in the depots. If the money for track and trains together is not there by then, they simply drive on. Otherwise the track is converted and
every old train is sold only after its follower is there. Rails that other trains, a level crossing or an unfinished branch stand in the way of are left
as they are, and the log says why. `data/renewal.json` remembers open work. A line on old rails stands in the list of problems with the reason, and is
converted as soon as there is clearly money for it. A new company that can pay for it starts with the fastest rails.

Corners (`trainbot/bends.py`): with both halves of a corner close together a train may drive 88 km/h at most. So new corners are a diagonal of half the
longest train, and short corners of lines that run are laid again beside the old ones, which go when the last train has left them.

New industries (`trainbot/fund.py`): when the server allows it and it pays back, the bot pays for a new mine or plant beside its lines.

**When money lies idle** (more than fifteen times the largest loan above the reserve) an improvement may take fifteen years to earn its price back, and
worn out trains are replaced whatever that earns: those past their maximum age, or less than 40% reliable. Worn out trains that rest without work are sold.

**Longer platforms** (`trainbot/longer.py`, `trainbot/front.py`). The bot makes the platforms of a line as long as the server allows trains to be, and then runs
fewer, longer trains there. Behind the platforms this happens while the trains run. When something stands there, the points on the other side move
outwards by up to four tiles; for that the trains of the line wait in their depots, about half a year of the game, at no more than three jobs at once.
If the game refuses the new piece, the old points are laid again. It is not possible for the end of a single track, for a station with a
separate way in and out, and where the land or the town does not allow it. The log names the reason.

**Traffic jams** (`trainbot/jams.py`): the growth loop also looks every two game days for trains that block each other. Waiting for cargo, a
platform or a breakdown is normal. For a real jam it takes one mild step at a time and looks at the result: start a stopped train that stands
in the way, let a train leave with the load it has, lay a missing piece of track again, turn a train round, or pass a red signal when the client
sees that the track ahead is free. When there are more trains than the cargo or the end station can use, the spare ones rest in a depot.
A train that rests goes back when cargo waits or the rating is low and nobody loads. Otherwise it goes to another line with the same cargo that can
use and reach it, and after 90 days it is sold, also when its line was moved. Nothing is sold while cargo waits or below a rating of 75%, or with
`OTTD_RENEW=0`. A train that you stopped yourself stays where it is. An engine
that much faster ones queue behind goes to rest. A line that jams gets no more trains; its lasting fix is named in the log. After a few tries the bot stops
and says where somebody has to look. A train that is lost first gets missing track repaired, then goes to the other end of its line when it can
reach that, and after 60 days to a depot, where it is sold if it is worn out. Only trains on lines the bot built are touched. `data/jams.json` is its memory.

**The bot checks itself** (`trainbot/faults.py`). Once a game month it lists what is wrong in its own company, in the log, on the live map and in
`data/faults.json`, and repairs what it can: a branch gets room for more trains when its station has grown or nobody waits there, a crowded single track
gets a second one, a line that earned nothing for two years is ended, land is levelled where no station fits, and trains get a lost depot visit back.
Stations where trains leave the way they came, tight bends and mines where no train waits are listed too. Tight bends are only listed, not repaired.

**Station ratings** (`trainbot/ratings.py`): the rating is the part of the production a station gets, and above 60% and 80% an industry also grows more
often than it shrinks. A line where a 112 km/h train always loads stops at 69%: the rest comes from a statue in the town the station is named after (10%),
a faster engine, or a train of less than three years old. The bot keeps an average of every source, says once a year why one stays under 75%, and buys
a statue when the extra cargo of all its stations in that town pays it back. Where none loads for long or a heap lies it
first makes the trains as long as the platforms allow, and adds trains when both stations can handle more; a line with one train then gets its second lane. Where that has no room it gets one to four passing places, so that three to nine trains fit on the single track. A town whose stations are too small to earn the statue back gets none, so those sources stay below 70%.
Between towns trains normally leave with whoever is there; where a train fills before the next ones come, it gets the order to wait for a full load,
so that one is loading most of the time (this needs a client built from the present source).
It looks on every round: a rating that falls 8 points within 45 days, or a heap below 50% where nobody loads, sounds an alarm in the log and the line
is checked for jams at once. Half a year after a remedy the log says what was expected and what came of it; one that did too little is not repeated there.
Once a year one line sums up all sources. The aim is 80%, where industries grow most. `data/ratings.json` is its memory.

A statue is bought as soon as the company has more spare cash than its largest loan, and when it should pay back within six years, or longer when
money has been lying idle. A rich company may buy several in one year, and that year's result then drops by their price (about 140,000 each in the 1950s).
In a test on one map, two games with statues and two without, 8 or 9 of them
had earned their price back in just under four years.

Double track is laid as one corridor, trains keep to the right. `docs/mainline.md` describes the file that records it, `docs/stations.md` how a busy station is rebuilt.
`tests/private_world.py` starts a private test world on your own PC.

## More sources on one main line

A new mine does not need its own line. `hook.py` gives it a station and a short branch that joins and leaves a double line that is already there:

```
python trainbot/merge.py find                    # lines with their ids, and pairs that could share track
python trainbot/hook.py options LINE             # which sources could join, with price, trains and yearly profit
python trainbot/hook.py plan SOURCE LINE
python trainbot/merge.py reserve ID --build      # station and branch; the main line cannot be left yet
python trainbot/merge.py switch ID --build       # opens the branch and buys the trains
python trainbot/merge.py watch ID 150 --build    # goes back by itself when a train is lost, crashed or stuck
python trainbot/merge.py back ID --build         # sends the trains to a depot and closes the branch
```

Without `--build` nothing is changed. All prices and profits are estimates. As much as possible goes to the shared end station; another destination is
chosen only when it earns clearly more. Branches cross the other lane, roads and rail in tunnels or on bridges, and are laid out for trains of 7 tiles.

`merge.py plan GUEST HOST` lets a finished line use part of another line's track where that way is shorter. Its old track stays, as the way back. In
our test this ran without trouble, but the shorter way did not bring measurably more income, so do not count on a gain.

How many trains: measured with `tests/capacity.py` on two maps, one run each, at 112 km/h, with two platforms at the shared end. Trains of 3 tiles
came to at most about 62 to 65 arrivals a year there, trains of 7 tiles to about 30 to 38. How many trains that is depends on the distance: with round
trips of about 440 tiles 18 trains of 3 tiles ran freely, with 250 tiles only 12. Beyond that they stand and wait, up to weeks. The bot plans for
three quarters of the lowest figure and refuses more. It counts the real number of platforms; that more platforms carry more trains is assumed, not
measured.

A separate line that is already there can move onto the main line. The bot looks at this by itself and offers it only when the source is expected to earn
at least half as much again and the price is back within a few years:

```
python trainbot/move.py options                  # what could move now, and why the other lines stay
python trainbot/move.py status
python trainbot/move.py back --build             # undo the last move
```

The branch starts at the old station when that is possible. The old trains go to their depot and are not sold, and the old track stays. After a year on
trial the bot compares: a line that earned less than before goes back by itself, as does one with a lost, crashed or stuck train.

A move pays when the source leaves cargo behind that the old single track with its one train could not take: the main line has room for more trains.
A longer ride alone does not pay, because every train then makes fewer trips. Measured on one map in the 1950s, against
the same world without the move: two coal lines went from one train to three or four, for about 97,000 to 139,000. The company then earned roughly 36,000
to 140,000 a year more, in three of five runs about 40,000, so the price is back after one to four years. Another line was moved as a test for a 37%
longer ride with six trains instead of five; it earned 5% less and went back by itself.

### All lines of one cargo together

`trainbot/gather.py` is part of `play` and works for every cargo. When there are several separate lines for a cargo and much money lies idle, it
compares each destination as the shared one for all of them and brings the sources there over one main line, one after the other. It does so when all
lines together are expected to earn at least as much as now over 15 years, the cost included, even if one of them loses a little. A source that would
make the whole worse stays apart, and the log says why with the figures. A small source counts only for the years it probably exists.

A young company builds separate lines, because sharing from the first loan on made it grow more slowly in tests. Once the loan is repaid or cash
lies idle, new sources join the main line of their cargo too, each as soon as nothing else on offer pays back faster.

The shared station gets more platforms as more sources join, as many as the land and the server (`station_spread`) allow. A station that can never get a third platform takes three sources at most; the next ones go to another station. Lines whose trains wear out get a second check-up, at a depot after unloading. When a council refuses, the bot plants trees and asks again. The old line runs on until the first train of the new one is on its way with a load; its trains
are sold only with `OTTD_RENEW` on, otherwise they wait in their depot. When a source closes, its trains go to another source on the same main line that
lacks trains, and its branch is closed. A branch that was not in use yet is taken away.

```powershell
python trainbot/gather.py plan coal               # compares the destinations; reads only
python trainbot/gather.py status                  # what has moved, what comes next, what stays apart and why
```

All figures of `plan` are estimates.

Known limit: where a branch joins, trains of the main line go first. In a test of twelve game years a few branch trains waited longer than a week there,
at worst 22 days, once behind a breakdown. They went on by themselves each time; the bot only steps in after 30 days.

## Tests

`python tests\run.py` checks the large things in plain words, in about half a minute and without a game. `--all` runs every detailed test, a word such as `trains` only what has
that word. `tests\check_planner.py` checks planned routes against a running game.
`tests\smoke.ps1` unpacks the zip and tests it from start to finish against a throwaway server on this PC; `tests/smoke.py` does
the same on Linux and macOS. GitHub runs them for every change.

## Licence

GPL v2, see `LICENSE.md`. The client is a modified version of [OpenTTD](https://www.openttd.org); all changes are in `client/`.
The licence texts of everything in the zip are in its `licences` folder and in `python\Lib\site-packages\*.dist-info`.
This project is not affiliated with the OpenTTD team.
