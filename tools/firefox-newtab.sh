#!/bin/sh
# Make Firefox open homebase on new tabs and as the home page.
# Uses Firefox's autoconfig (two small files in the Firefox install folder),
# so it needs root:   sudo ~/homebase/tools/firefox-newtab.sh
# Undo:               sudo ~/homebase/tools/firefox-newtab.sh --remove
# These files aren't owned by the firefox package, so updates leave them alone.
set -e
FF=/usr/lib64/firefox
URL=http://127.0.0.1:8600/
if [ "$1" = "--remove" ]; then
  rm -f "$FF/defaults/pref/homebase-autoconfig.js" "$FF/homebase.cfg"
  echo "Removed. Restart Firefox."
  exit 0
fi
cat > "$FF/defaults/pref/homebase-autoconfig.js" <<'JS'
pref("general.config.filename", "homebase.cfg");
pref("general.config.obscure_value", 0);
pref("general.config.sandbox_enabled", false);
JS
cat > "$FF/homebase.cfg" <<CFG
// homebase: new tabs and the home page open the start page (first line must be a comment)
defaultPref("browser.startup.homepage", "$URL");
try {
  const { AboutNewTab } = ChromeUtils.importESModule("resource:///modules/AboutNewTab.sys.mjs");
  AboutNewTab.newTabURL = "$URL";
} catch (e) {
  Components.utils.reportError("homebase.cfg: " + e);
}
CFG
echo "Done. Restart Firefox: new tabs now open $URL"
