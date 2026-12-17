import sys

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "assign_key":
        from resources.lib.keymap import assign_key

        assign_key()
    elif len(sys.argv) > 2 and sys.argv[1] == "assign_panel_key":
        from resources.lib.keymap import assign_panel_key

        assign_panel_key(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == "download_engine":
        from resources.lib.controller import install_engine

        install_engine()
    elif len(sys.argv) > 1 and sys.argv[1] in ("clear_data", "remove_engine"):
        from resources.lib.maintenance import run

        run(sys.argv[1])
    elif len(sys.argv) > 1 and sys.argv[1] == "capture":
        from resources.lib.controller import run_manual

        run_manual()
    elif len(sys.argv) > 1 and sys.argv[1] == "setup":
        from resources.lib.home import show

        show()
    elif len(sys.argv) > 1 and sys.argv[1] == "test_connection":
        from resources.lib.connection import run

        run()
    elif len(sys.argv) > 1 and sys.argv[1] == "manage_servers":
        from resources.lib.first_setup import show_servers

        show_servers()
    elif len(sys.argv) > 2 and sys.argv[1] == "settings_action":
        from resources.lib.first_run import native_setup_lock
        from resources.lib.home import run_settings_action

        with native_setup_lock() as free:
            if free:
                run_settings_action(sys.argv[2])
    elif len(sys.argv) > 1 and sys.argv[1] == "web_server_warning":
        from resources.lib.first_run import native_setup_lock
        from resources.lib.home import web_server_warning

        with native_setup_lock() as free:  # the start page warns itself over its own Settings
            if free:
                web_server_warning()
    elif len(sys.argv) > 1 and sys.argv[1] == "diagnostics":
        from resources.lib.diagnostics import show

        show()
    else:
        import xbmc
        import xbmcaddon

        # Over full-screen video: X-Ray. Opened from the add-on list: settings.
        if xbmc.getCondVisibility("VideoPlayer.IsFullscreen"):
            from resources.lib.controller import run_manual

            run_manual()
        else:
            from resources.lib.home import show

            show()
