#!/bin/sh
# Installs homebase as a user service that starts at login.
set -e
mkdir -p ~/.config/systemd/user
cp "$(dirname "$0")/homebase.service" ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now homebase.service
systemctl --user restart homebase.service
echo "homebase running on http://127.0.0.1:8600/"
