# openttd-mcp-client

A train-building bot, a read-only MCP server and a live map for **OpenTTD 16.0** on Windows.

> **Experimental.** The bot spends your company's money. Try it on a server of your own first, and always look at a dry run
> before you use `--build`.

- **Bot:** plans two-track railways between towns, builds them, buys the trains and starts them. It joins a multiplayer
  server as its own invisible client, in your company. Every action is a normal game command, checked by the server.
- **MCP server:** lets an AI assistant such as Claude read your running game. It opens the game without write rights.
- **Live map:** a local web page with your trains, companies and what the bot is doing.

Only use the bot on servers where the owner and the other players are fine with it.

## Install

You need 64-bit Windows 10 or 11. Nothing else has to be installed: Python, the game client and its graphics are in the zip.

1. Download `openttd-trainbot-win64.zip` from the [releases page](https://github.com/brammittendorff/openttd-mcp-client/releases).
2. Unpack it in a folder of your own, for example `C:\Games`. Do not run it from inside the zip.
3. Copy `.env.example` to `.env` and fill it in with Notepad.
4. Run `start.cmd`, then type `bot.cmd status` in a terminal in that folder.

The programs are not signed, so Windows may ask whether you trust them. A virus scanner may also flag them, because the live
map and the MCP server read the memory of your running game. They only read it and never write to it. If you do not want to
trust a download, build it yourself. The release lists the zip's SHA-256 in `SHA256SUMS.txt`.

### Build it yourself

You need Windows x64, Python 3.13, Git, Visual Studio Build Tools (C++ with CMake) and [vcpkg](https://github.com/microsoft/vcpkg).

```powershell
pip install -r requirements.txt
client\build.ps1 -Vcpkg C:\vcpkg          # downloads the official source, applies our patch and builds it
client\graphics.ps1                       # free OpenGFX graphics; the game does not start without any
copy .env.example .env                    # then fill it in
.\package.ps1                             # optional: makes the same zip as the download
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

```powershell
.\start.cmd
.\bot.cmd status
.\bot.cmd towns
.\bot.cmd add "Town A" "Town B" 6
.\bot.cmd run                # plans and prices only
.\bot.cmd run --build        # builds, spending company money
.\stop.cmd
```

- Create the file `data\STOP` to halt building at once; delete it to allow building again.
- The bot never spends below `BOT_RESERVE` and refuses to work on another server or in another company than `.env` says.
- It never joins other lines or makes level crossings. To make a station reach more people it may remove up to two houses.

**Live map:** run `map.cmd`, then open <http://127.0.0.1:8765>.

**MCP server:** add this to your MCP client, with your own folder. If you built it yourself, use `python` as the command.

```json
{"mcpServers": {"openttd": {"command": "C:\\Games\\openttd-trainbot\\python\\python.exe", "args": ["C:\\Games\\openttd-trainbot\\trainbot\\server.py"]}}}
```

The MCP server and live map read the memory of the official **16.0 win64** game. Any other build is refused.

## Tests

`python tests\test_builder.py` needs no game. `tests\check_planner.py` checks planned routes against a running game.
`tests\smoke.ps1` unpacks the zip and tests it from start to finish against a throwaway server on this PC. GitHub runs it for every change.

## Licence

GPL v2, see `LICENSE.md`. The client is a modified version of [OpenTTD](https://www.openttd.org); all changes are in `client/`.
The licence texts of everything in the zip are in its `licences` folder and in `python\Lib\site-packages\*.dist-info`.
This project is not affiliated with the OpenTTD team.
