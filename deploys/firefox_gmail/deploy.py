import io
import json

from pyinfra import host
from pyinfra.facts.files import File, FileContents
from pyinfra.operations import files, server

from operations.filesystem import dirname_of
from operations.user import get_user_name

user = get_user_name()

firefox_gmail = host.data.firefox_gmail

if firefox_gmail["enabled"]:
    icon_base = f"/home/{user}/.local/share/icons/hicolor"
    pixmaps_dir = f"/home/{user}/.local/share/pixmaps"
    applications_dir = f"/home/{user}/.local/share/applications"
    profile_dir = f"/home/{user}/snap/firefox/common/.mozilla/firefox/gmail.pwa"
    registry_path = f"{profile_dir}/taskbartabs/taskbartabs.json"
    desktop_name = "firefox-gmail.desktop"
    icon_name = "firefox-gmail"
    tab_id = "7e027122-6060-40ef-bfca-68f8b1c835af"
    url = "https://mail.google.com"
    name = "Gmail"

    for path in (
        applications_dir,
        f"{icon_base}/256x256/apps",
        f"{icon_base}/512x512/apps",
        pixmaps_dir,
    ):
        files.directory(
            name="Ensure directory " + path,
            path=path,
            user=user,
            group=user,
            mode="755",
        )

    files.directory(
        name="Ensure Gmail Firefox profile",
        path=profile_dir,
        user=user,
        group=user,
        mode="700",
    )
    files.directory(
        name="Ensure directory " + f"{profile_dir}/taskbartabs",
        path=f"{profile_dir}/taskbartabs",
        user=user,
        group=user,
        mode="755",
    )

    if not host.get_fact(File, path=f"{profile_dir}/prefs.js"):
        files.file(
            name="Create Gmail Firefox prefs.js",
            path=f"{profile_dir}/prefs.js",
            user=user,
            group=user,
            mode="644",
            touch=True,
        )

    files.put(
        name="Enable taskbar tabs in Gmail Firefox profile",
        src=io.StringIO('user_pref("browser.taskbarTabs.enabled", true);\n'),
        dest=f"{profile_dir}/user.js",
        user=user,
        group=user,
        mode="644",
    )

    if not host.get_fact(FileContents, path=registry_path):
        files.put(
            name="Seed Gmail Firefox taskbar tabs registry",
            src=io.StringIO(
                json.dumps(
                    {
                        "version": 1,
                        "taskbarTabs": [
                            {
                                "id": tab_id,
                                "scopes": [{"hostname": "mail.google.com"}],
                                "userContextId": 0,
                                "startUrl": url,
                                "name": name,
                                "shortcutRelativePath": desktop_name,
                            }
                        ],
                    },
                    indent=2,
                )
                + "\n"
            ),
            dest=registry_path,
            user=user,
            group=user,
            mode="644",
        )

    icon_256 = files.put(
        name="Install Gmail icon to hicolor 256x256",
        src=f"{dirname_of(__file__)}/files/icons/gmail-256.png",
        dest=f"{icon_base}/256x256/apps/{icon_name}.png",
        user=user,
        group=user,
        mode="644",
    )
    icon_512 = files.put(
        name="Install Gmail icon to hicolor 512x512",
        src=f"{dirname_of(__file__)}/files/icons/gmail-512.png",
        dest=f"{icon_base}/512x512/apps/{icon_name}.png",
        user=user,
        group=user,
        mode="644",
    )
    files.put(
        name="Install Gmail icon to pixmaps",
        src=f"{dirname_of(__file__)}/files/icons/gmail-256.png",
        dest=f"{pixmaps_dir}/{icon_name}.png",
        user=user,
        group=user,
        mode="644",
    )

    desktop_content = f"""[Desktop Entry]
Version=1.0
Type=Application
Name={name}
Exec=firefox --name=firefox_firefox.gmail --no-remote --profile "{profile_dir}" -taskbar-tab {tab_id} -new-window "{url}"
Icon={icon_name}
Terminal=false
Categories=Network;WebBrowser;
StartupNotify=true
StartupWMClass=firefox_firefox.gmail
"""
    desktop_entry = files.put(
        name="Install Gmail taskbar tab .desktop entry",
        src=io.StringIO(desktop_content),
        dest=f"{applications_dir}/{desktop_name}",
        user=user,
        group=user,
        mode="644",
    )

    server.shell(
        name="Refresh desktop database",
        commands=[
            f"update-desktop-database {applications_dir} 2>/dev/null || true",
            f"gtk-update-icon-cache -f -t {icon_base} >/dev/null 2>&1 || true",
        ],
        _if=lambda: desktop_entry.changed or icon_256.changed or icon_512.changed,
    )
