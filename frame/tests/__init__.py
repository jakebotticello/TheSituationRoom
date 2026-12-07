from frame import host

# pystray names a Win32 window class after id(tray) and never unregisters one for a tray that was not run, so a later
# tray on a recycled id fails "Class already exists" (WinError 1410). No unit test runs a tray: register none.
host.Tray._register_class = lambda self: 0
