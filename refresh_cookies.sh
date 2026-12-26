#!/usr/bin/env bash
set -euo pipefail

die() {
    printf '❌ %s\n' "$*" >&2
    exit 1
}

(( $# <= 1 )) || die 'Использование: bash refresh_cookies.sh [путь_к_файлу]'
source_file="${1-./soundcloud_cookies.txt}"
target_file=/opt/freedom-music-beta/soundcloud_cookies.txt
service=music-bot-bot

[[ -f "$source_file" && -r "$source_file" ]] ||
    die "Файл не найден или недоступен для чтения: $source_file"

umask 077
temp=""
trap 'if [[ -n "$temp" ]]; then rm -f -- "$temp"; fi' EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
temp=$(mktemp -- /opt/freedom-music-beta/.soundcloud_cookies.XXXXXX) ||
    die 'Не удалось создать временный файл'
cat -- "$source_file" > "$temp" || die 'Не удалось скопировать cookies'

sed -i -E \
    's/^(#HttpOnly_)?soundcloud\.com\tFALSE(\t\/\tTRUE\t[0-9]+\toauth(_refresh)?_token\t)/\1.soundcloud.com\tTRUE\2/' \
    -- "$temp" || die 'Не удалось исправить домен cookies'

if ! python3 - "$temp" <<'PY'
import base64
import json
import sys
import time


def fail(message):
    sys.exit(f"❌ {message}")


found = False
now = int(time.time())
try:
    with open(sys.argv[1], encoding="utf-8-sig") as cookies:
        for line in cookies:
            fields = line.rstrip("\r\n").split("\t")
            if len(fields) != 7 or fields[5] != "oauth_token":
                continue

            domain = fields[0]
            if domain.startswith("#HttpOnly_"):
                domain = domain[len("#HttpOnly_"):]
            if domain not in {"soundcloud.com", ".soundcloud.com"}:
                continue

            try:
                header, payload, signature = fields[6].split(".")
                if not all((header, payload, signature)):
                    raise ValueError
                payload += "=" * (-len(payload) % 4)
                claims = json.loads(base64.b64decode(payload, altchars=b"-_", validate=True))
                exp = claims["exp"]
                if type(exp) is not int:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                fail("Некорректный JWT или поле exp в oauth_token")

            if exp <= now:
                fail("Срок действия oauth_token истёк")
            print(f"✅ Токен живой (истекает через {exp - now} сек)")
            found = True
except (OSError, UnicodeError):
    fail("Не удалось прочитать файл cookies")

if not found:
    fail("В файле отсутствует oauth_token для SoundCloud")
PY
then
    die 'Проверка oauth_token завершилась ошибкой'
fi

chmod 600 -- "$temp" || die 'Не удалось установить права 600'
mv -fT -- "$temp" "$target_file" || die 'Не удалось установить файл cookies'
temp=""
rm -f -- "$target_file.lock" || die 'Не удалось удалить lock-файл'

systemctl restart "$service" || die "Не удалось перезапустить $service"
sleep 3
service_state=0
systemctl is-active --quiet "$service" || service_state=$?

journal_lines=$(journalctl -u "$service" -n 20 --no-pager) ||
    die "Не удалось прочитать журнал $service"
if matches=$(grep -iE 'cookie|auth' <<< "$journal_lines"); then
    printf '%s\n' "$matches" |
        sed -E 's/[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+/[JWT скрыт]/g'
else
    grep_status=$?
    (( grep_status == 1 )) || die 'Не удалось отфильтровать журнал'
    printf 'В последних 20 строках журнала нет совпадений по cookie или auth.\n'
fi

(( service_state == 0 )) || die "Сервис $service не активен после перезапуска"
printf '✅ Cookies обновлены, сервис активен\n'
