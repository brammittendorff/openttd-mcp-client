# openttd-mcp-client

A train-building bot, a read-only MCP server and a live map for **OpenTTD 16.0** on Windows.

- **Bot:** plans two-track railways between towns, builds them, buys the trains and starts them. It joins a multiplayer
  server as its own invisible client, in your company. Every action is a normal game command, checked by the server.
- **MCP server:** lets an AI assistant such as Claude read your running game. It opens the game without write rights.
- **Live map:** a local web page with your trains, companies and what the bot is doing.

Only use the bot on servers where the owner and the other players are fine with it.

## Install

You need Windows x64, Python 3.13, Git, Visual Studio Build Tools (C++ with CMake) and [vcpkg](https://github.com/microsoft/vcpkg).

```powershell
pip install -r requirements.txt
copy .env.example .env                    # then fill it in
client\build.ps1 -Vcpkg C:\vcpkg          # downloads the official source, applies our patch and builds it
```

The bot also needs OpenTTD's base graphics. If your game has downloaded them, they are found automatically.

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
- the server host types the `authorized_key add ...` command that `bot.py status` shows, or
- point `OTTD_IDENTITY_FILE` at the `secrets.cfg` of a player who is already allowed.

Then restart the bot. A `secrets.cfg` is a private key: never share it.

## Use

```powershell
.\start_bot.ps1
python trainbot\bot.py status
python trainbot\bot.py towns
python trainbot\bot.py add "Town A" "Town B" 6
python trainbot\bot.py run                # plans and prices only
python trainbot\bot.py run --build        # builds, spending company money
.\stop_bot.ps1
```

- Create the file `data\STOP` to halt building at once; delete it to allow building again.
- The bot never spends below `BOT_RESERVE` and refuses to work on another server or in another company than `.env` says.
- It never joins other lines or makes level crossings. To make a station reach more people it may remove up to two houses.

**Live map:** `python trainbot\live_view.py`, then open <http://127.0.0.1:8765>. You can do everything above on this page:

1. **Start bot.** The page shows whether the bot is in your company. If the company does not allow it yet, the page shows the
   exact command for the server host. Then press **Restart bot**.
2. **Plan a line.** Type two towns or pick them on the map, choose the number of trains and press **Check price**. This builds
   nothing. It shows the cost, the distance and the people near the stations.
3. **Build for £...** builds that one line. Your lines are listed with their state, and the reason when one fails.
4. **Emergency stop** halts all building and spending at once (it creates `data\STOP`). Trains keep running.
   **Allow building again** removes the file. A line that was stopped halfway stays in the game: check it there.

A build goes on when you close the page or `live_view.py`. The page only works on this PC, and only the page itself can press its
buttons. Without `OTTD_SERVER` in `.env` it is a plain map without buttons.

**MCP server:** add this to your MCP client:

```json
{"mcpServers": {"openttd": {"command": "python", "args": ["C:\\path\\to\\openttd-mcp-client\\trainbot\\server.py"]}}}
```

The MCP server and live map read the memory of the official **16.0 win64** game. Any other build is refused.

## Tests

`python tests\test_builder.py` and `python tests\test_live_control.py` need no game. `tests\check_planner.py` checks planned routes against a running game.

## Licence

GPL v2, see `LICENSE.md`. The client is a modified version of [OpenTTD](https://www.openttd.org); all changes are in `client/`.
This project is not affiliated with the OpenTTD team.
