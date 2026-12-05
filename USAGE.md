# Usage Documentation

## Communication with the engine

The link used for communication is not specified by the AEI protocol. This
implementation uses either stdio or a socket for the communication. Stdio is
the preferred method for general operation, but in certain programming
languages or environments it may be easier to use socket communication.

When using a socket the controller will listen on an ip and port given to the
engine by adding "--server <dotted quad ip>" and "--port <port number>" options
to its command line. The engine should connect to the specified address and
expect the AEI protocol identifier from the controller.

## analyze

A simple script that runs an engine and has it search a given position or
move sequence. As an example use it with simple_engine.py that just makes a
random moves:

```bash
cp analyze_example.cfg analyze.cfg
analyze example_position.txt
```

If you replace the simple_engine.py with your own bot that implements AEI you
can point your bot at any position.

## roundrobin

Plays engines against each other in a round robin tournament.  This is a very
handy way to test your bot against other bots.

The example_roundrobin.cfg contains a config for playing simple_engine against
itself.  It is a good idea to try doing this first to make sure the AEI
tournament is working properly before you put your own bot in there.

First you'll need to make a copy of the example cfg file:

```bash
cp roundrobin_example.cfg roundrobin.cfg
```

To run the tournament you start it from the commandline:

```bash
roundrobin
```

Example of the output:

```
Number of rounds:  100
At timecontrol 3s/30s/100/60s/10m
Giving these settings to all bots:
hash: 50
27s
 +-----------------+
8| . . r r R . . . |
7| r . . . . . . . |
6| . . x . . x h . |
5| H . . . . . . . |
4| . . h H . R R r |
3| R D x . . x . . |
2| . C . . R . . . |
1| . R . . . D . M |
 +-----------------+
   a b c d e f g h
Random beat Randomer because of g playing side g
After round 1 and 0s:
Random has 1 wins and 0 timeouts
    1 by g
Randomer has 0 wins and 0 timeouts

...

66g
 +-----------------+
8| . . . C . . . . |
7| . . . . . . . . |
6| R . x . . x . R |
5| . H . . . . . . |
4| . . . . . . . . |
3| . . x . . x . . |
2| . . . . . . . . |
1| . . . . d . . . |
 +-----------------+
   a b c d e f g h
Randomer beat Random because of e playing side g
After round 100 and 2m22s:
Random has 59 wins and 0 timeouts
    4 by e
    5 by m
    50 by g
Randomer has 41 wins and 0 timeouts
    5 by m
    8 by e
    28 by g
```

The example tournament only has two bot players.  To add additional players
add a new section and add the commandline to execute the player (this should be
an executable that responds to the AEI protocol), e.g.

```ini
[MyBot]
cmdline = ./my_bot
```

And to add the bot to the tournament modify the bots property:

```ini
bots = random randomer MyBot
```

or simply replacing one with your own:

```ini
bots = random MyBot
```

## getMove and Older Bots

Older bots still implement the getMove interface for Arimaa.  To use these bots
with an AEI controller you can use the `adapt.py` adapter script written by
Greg Clark and available as part of his [Arimaa client](https://bitbucket.org/Rabbits/arimaa-client).  Place the executable for the
bot and `adapt.py` in the AEI directory and configure the bot. For example if
you download bot_fairy from [arimaa.com](http://arimaa.com/arimaa/download/)
you can add it to `roundrobin.cfg` like this:

```ini
[Fairy]
cmdline = python adapt.py . Fairy
```

Don't forget to also modify the bots property to add it to the list of bots
that take part in the tournament.

## gameroom

AEI controller that connects to the arimaa.com gameroom and plays a game.

Similiar to roundrobin or analyze above you'll need to first setup
a `gameroom.cfg` file with the bot configuration and gameroom login
information.

Then starting a new game is as simple as:

```bash
gameroom [side]
```

The first usage starts a single game and waits for an opponent, after which
it plays a full game with that opponent. <side> indicates the side to play
and should be either 'g' for Gold or 's' for Silver, or if not specified,
then it is s. (w or b will also work but may be removed in the future)

To join an existing game use:

```bash
gameroom play|move <opponent name or game number> [side]
```

This starts an engine then plays a game or move on the server as
specified by the command line arguments. Configuration is provided in the file
`gameroom.cfg`.

The second usage joins a game and either plays a full game or just one move.
'play' indicates the full game should be played. 'move' will play only one
move at most then exit, if it is the opponent's move the interface will exit
immediately. This is handy for postal games. As in the first usage, <side>
optionally indicates which side to play.

`-c` names another configuration file and `-b` another bot section in it.
`-o NAME=VALUE` (which may be repeated) sets an engine option for this run
only, after the section's `bot_` options, such as a setting the engine
offers for one game:

```bash
gameroom -o visits=800 play bot_foo
```

## postal_controller

Monitors and directs a bot to play in all of its postal games.

Regular usage just involves setting up a `gameroom.cfg` file with the
desired bot settings and simply running:

```bash
postal_controller
```

If needed you can create a [postal] section in `gameroom.cfg` with log
settings or specific bot sections to use in certain games, see the
`gameroom_example.cfg` file for details.

To cleanly exit the controller after the current move is played create a file
called `stop_postal` in the directory `postal_controller` was run from.

## invite_controller

Keeps a bot logged in to the arimaa.com gameroom lobby and plays the games
other players invite it to.

Add an `[invites]` section to `gameroom.cfg` listing the time controls the
bot accepts (see `gameroom_example.cfg`), then run:

```bash
invite_controller [-b BOT]
```

The bot is the `-b` section, or `default_engine` without it. Settings for
one bot can go in a section named after it, such as
`[bot_example.invites]`; each setting there overrides the one in
`[invites]`.

Each entry in `timecontrols` is a time control whose fields can also be
ranges or wildcards: `-1m/-10m/*/*/-2h/*` accepts any move time up to a
minute and reserve up to ten minutes for games with a limit of at most two
hours. A range's bounds are inclusive (`30s-2m`, `-2m` for at most, `2m-`
for at least), `*` accepts anything, and values are compared as times, so
`1m` matches `60s`. As in a time control, 0 in the last three fields means
no limit (larger than any bound), fields left off the end take their
defaults (`100/0/0/0`, but a percent of 0 when only two fields are
given, as for a time control), and a game limit in turns (`80t`, `-80t`)
only matches invitations with a turn limit.

It logs in the way the web gameroom does and asks the lobby for its state
every 20 to 30 seconds. That keeps the bot listed as online, which clients
such as Howdah require before they offer to invite it. Invitations with an
allowed time control and rated setting are accepted, up to `max_games` at a
time, and each game is played by running `gameroom play <game number>
<side>` with the same configuration (so `max_bots` in `[global]` should be
at least `max_games`). Other invitations are declined with a reason the
inviter sees.

With `count_run_dir = yes`, every game with a live run file in
`[global]`'s `run_dir` counts toward `max_games`, not just the
controller's own. Another program that plays for the same engine (from
another account, say) shares the limit by writing a run file there: a
file ending in `.bot` that holds its process id, counted while that
process lives. Those games also turn the "invite me" setting off, as
below, while they fill every slot; the bot stays logged in and online.

While all `max_games` games are being played the controller turns off the
account's "invite me" setting, so the lobby stops offering to invite it,
and turns it back on when a game ends. On exit it leaves the setting as it
found it.

To exit the controller create a file called `stop_invites` in the directory
it was run from. Games already started keep playing.
