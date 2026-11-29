#!/usr/bin/env bash

network_retry() {
    local max_attempts="${NETWORK_RETRY_MAX:-5}"
    local delay_seconds="${NETWORK_RETRY_DELAY:-5}"
    local attempt=1
    local exit_code

    while true; do
        "$@" && return 0
        exit_code=$?
        if ((attempt >= max_attempts)); then
            return "$exit_code"
        fi

        echo "网络命令失败，${delay_seconds}s 后重试 ($attempt/$max_attempts): $*" >&2
        sleep "$delay_seconds"
        attempt=$((attempt + 1))
        delay_seconds=$((delay_seconds * 2))
    done
}

git_retry() {
    local max_attempts="${NETWORK_RETRY_MAX:-5}"
    local delay_seconds="${NETWORK_RETRY_DELAY:-5}"
    local attempt=1
    local exit_code
    local clone_target=""

    if [[ ${1:-} == "clone" ]]; then
        clone_target="${!#}"
    fi

    while true; do
        if git -c http.lowSpeedLimit=1000 -c http.lowSpeedTime=60 "$@"; then
            return 0
        else
            exit_code=$?
        fi
        if ((attempt >= max_attempts)); then
            return "$exit_code"
        fi

        if [[ -n "$clone_target" && -e "$clone_target" ]]; then
            rm -rf "$clone_target"
        fi

        echo "Git 网络操作失败，${delay_seconds}s 后重试 ($attempt/$max_attempts): git $*" >&2
        sleep "$delay_seconds"
        attempt=$((attempt + 1))
        delay_seconds=$((delay_seconds * 2))
    done
}

curl_retry() {
    if [[ ${S20P_AUTOBUILD:-0} == 1 ]]; then
        python3 "${S20P_CI_DIR:?}/http_record.py" "${S20P_HTTP_LOG:?}" \
            curl --retry 3 --retry-delay 2 --retry-all-errors "$@"
        return
    fi
    network_retry curl --retry 3 --retry-delay 2 --retry-all-errors "$@"
}

wget_retry() {
    if [[ ${S20P_AUTOBUILD:-0} == 1 ]]; then
        python3 "${S20P_CI_DIR:?}/http_record.py" "${S20P_HTTP_LOG:?}" \
            wget --tries=3 --waitretry=2 "$@"
        return
    fi
    network_retry wget --tries=3 --waitretry=2 "$@"
}
