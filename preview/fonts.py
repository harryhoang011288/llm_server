"""system-ui: Inter for both (close to what Apple and Windows devices show); real devices use their own font."""
import pathlib
import subprocess
d = pathlib.Path.home() / ".config/fontconfig"
d.mkdir(parents=True, exist_ok=True)
(d / "fonts.conf").write_text("""<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "fonts.dtd"><fontconfig>
<match target="pattern"><test name="family"><string>system-ui</string></test><edit name="family" mode="assign" binding="strong"><string>Inter</string></edit></match>
<match target="pattern"><test name="family"><string>sans-serif</string></test><edit name="family" mode="prepend" binding="strong"><string>Inter</string></edit></match>
</fontconfig>""")
subprocess.run(["fc-cache", "-f"], check=True)
print(subprocess.run("fc-match system-ui; fc-match sans-serif; fc-list | grep -i -c inter", shell=True, capture_output=True, text=True).stdout)
