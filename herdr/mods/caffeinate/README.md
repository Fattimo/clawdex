# Caffeinate footer

Click the idle cup / **Awake** label or **+** for 60 minutes; each **+** adds
another 60 minutes to the current deadline. **−** stops the whole timer. The active label shows rounded-up remaining
minutes, refreshed every five seconds. The compact footer uses Herdr's theme
tokens, 11px text, 25px rounded buttons, hover/pressed states and a 13px outline
cup icon to match the neighboring footer controls.

The local Python helper runs `/usr/bin/caffeinate -di -t SECONDS -w HERDR_PID`.
It confirms the replacement's display and system sleep assertions before
stopping the old process. Only the process whose PID and full command match
its locked state in `data/caffeinate/` is stopped. It never stops unrelated
caffeinate processes.

Deadlines use macOS's shared `CLOCK_UPTIME_RAW` clock: Apple's Python 3.9
`time.monotonic()` has a per-process origin and cannot persist a countdown
between helper invocations.

Closing or reloading this mod stops its timer using Herdr's `close` hook.
Quitting Herdr also stops it; `-w` releases assertions when Herdr exits even
if the window process crashes. The `-t` timeout independently bounds its life.
Changing tabs or hiding the window keeps it active. A fresh app launch starts
off. Commands `caffeinate.extend` and `caffeinate.stop` use the same actions as
the buttons. No effects run during `herdr-app check`.
