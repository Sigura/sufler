# Wayland

Sufler runs the same on X11 and on Wayland. The notebook runs Plasma 5.27 on X11 today; Plasma 6 uses Wayland by default and its X11 session is being retired, so a move to the next Kubuntu release brings Wayland. Decided on 2027-01-02: Wayland is supported from now on, with no separate Desktop implementation.

## Why nothing has to be ported

Sufler makes no call to the display server. What it takes from the desktop goes through three things that work the same on both:

| Part | How | On Wayland |
|---|---|---|
| Sound | `parec` on `@DEFAULT_SOURCE@` and `@DEFAULT_MONITOR@` (`mic` and `others` in `config.toml`) | Plasma 6 runs PipeWire with its PulseAudio server, which answers `parec` and both names |
| The window | a browser page the hub serves; `sufler` opens it with the default browser | the same page |
| The coding task | the Chrome extension reads the bound tab, takes tab screenshots and writes the clipboard through Chrome | the same: its hotkeys (`Alt+Shift+B`, `Alt+Shift+S`) are Chrome shortcuts, not global ones |

The Desktop interface planned at first (active window title with `xdotool`, the primary selection with `xclip`, screenshots with `import`, global key grabs) was never built: the extension took that job. `wmctrl` and `xdotool` do not see Wayland windows, and nothing in Sufler uses them.

## What gets better

- Screen sharing goes through a portal where you pick one window or one screen, so sharing the whole desktop by mistake is harder, and when you share one window, the Sufler window stays out of the call even on the same screen.
- A window cannot take the keyboard without being asked to, which is the rule Sufler wants.

## If desktop capture outside the browser is ever built

Reading a window that is not a Chrome tab would need KDE's own interfaces on Wayland, and other Wayland desktops would need their own code. Estimated at 2 to 4 days; nothing planned needs it.

| Call | X11 | Wayland |
|---|---|---|
| Active window title | `xdotool` | KWin over D-Bus or a KWin script |
| Selected text | `xclip -o -selection primary` | `wl-paste --primary` |
| Screenshot | `import` | the desktop portal, which asks for permission, or KWin's screenshot call with a permission in the app's desktop file |
| Global shortcuts | key grab | KDE's global shortcut service or the shortcuts portal |

## Not checked yet

On a Plasma 6 Wayland session (scenario way-01): both sound streams record, the extension's two hotkeys work, the copy reaches the clipboard, and the bound tab is read. The container has no PipeWire session manager and no Wayland compositor, so this runs on the notebook.
