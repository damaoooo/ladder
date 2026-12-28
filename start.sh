#!/bin/bash

# 历史由父 shell 管理，所以过滤规则必须通过 source 加载。
if [[ ${1-} == --private-history ]]; then
    if [[ -n ${BASH_VERSION-} && ${BASH_SOURCE[0]} != "$0" ]]; then
        # HISTIGNORE 使用冒号分隔 glob 规则，保留用户已有的规则。
        _ladder_history_rules=$'*start.sh*[ \t]-p[ \t]*:*start.sh*[ \t]--password[ \t]*:*start.sh*[ \t]--password=*'
        if [[ :${HISTIGNORE-}: != *":${_ladder_history_rules}:"* ]]; then
            HISTIGNORE="${HISTIGNORE:+${HISTIGNORE}:}${_ladder_history_rules}"
        fi
        unset _ladder_history_rules
        return 0
    fi
    if [[ -n ${ZSH_VERSION-} && ${ZSH_EVAL_CONTEXT-} == *:file ]]; then
        _ladder_filter_history() {
            emulate -L zsh
            local word saw_script=0
            local -a words
            words=( "${(@z)1}" )
            for word in "${words[@]}"; do
                case "${(Q)word}" in
                    start.sh|*/start.sh) saw_script=1 ;;
                    -p|--password|--password=*) (( saw_script )) && return 1 ;;
                esac
            done
            return 0
        }
        autoload -Uz add-zsh-hook
        add-zsh-hook zshaddhistory _ladder_filter_history
        return $?
    fi
    echo "请在当前 Bash 或 zsh 中运行 source ./start.sh --private-history" >&2
    return 2 2>/dev/null || exit 2
fi

# 添加颜色变量
RED="\e[31m"           # 红色
GREEN="\e[32m"         # 绿色
YELLOW="\e[33m"        # 黄色
RESET="\e[0m"          # 重置颜色
export DEBIAN_FRONTEND=noninteractive

# 添加函数以显示不同颜色的消息
print_message() {
    local message="$1"
    local color="$2"
    echo -e "${color}${message}${RESET}"
}

apt_get() {
    apt-get -o DPkg::Lock::Timeout=600 "$@"
}

usage() {
    echo "用法: bash start.sh [-d 域名 -p 密码]"
    echo "Bash 或 zsh 用户可先运行 source ./start.sh --private-history，跳过保存带密码的启动命令。"
    echo "无参数时交互输入。可用 --dns_name 和 --password 指定长选项。"
}

argument_error() {
    echo "$1" >&2
    usage >&2
    exit 2
}

non_interactive=false
DNS_FULL_NAME=''
password=''
if (( $# > 0 )); then
    non_interactive=true
    while (( $# > 0 )); do
        case "$1" in
            -h|--help) usage; exit 0 ;;
            -d|--dns_name|-p|--password)
                [[ $# -ge 2 && -n $2 && $2 != -* ]] || argument_error "$1 缺少参数值"
                case "$1" in
                    -d|--dns_name) DNS_FULL_NAME=$2 ;;
                    -p|--password) password=$2 ;;
                esac
                shift 2
                ;;
            --dns_name=*) DNS_FULL_NAME=${1#*=}; shift ;;
            --password=*) password=${1#*=}; shift ;;
            *) argument_error "无法识别的参数" ;;
        esac
    done
    [[ -n $DNS_FULL_NAME && -n $password ]] || argument_error "非交互模式需要域名和密码"
fi

if (( EUID != 0 )); then
    print_message "Please run this script as root user!" "$RED"
    exit 1
fi

if command -v docker &> /dev/null; then
    print_message "Docker is already installed!" "$GREEN"
else
    print_message "Docker is not installed! Will Install it..." "$RED"
    # Install Docker
    curl -fsSL https://get.docker.com -o get-docker.sh
    sh get-docker.sh
fi


# docker get 
docker pull gogost/gost:3.0.0-rc8
docker pull ghcr.io/xtls/xray-core
docker pull certbot/dns-cloudflare
docker pull tobyxdd/hysteria
docker pull nginx

if command -v apt-get &> /dev/null; then
    apt_get update > /dev/null
    apt_get install -y git python3 python3-pip iptables-persistent > /dev/null
elif command -v dnf &> /dev/null; then
    dnf install -y git python3 python3-pip iptables-persistent > /dev/null
elif command -v yum &> /dev/null; then
    yum install -y git python3 python3-pip iptables-persistent > /dev/null
elif command -v pacman &> /dev/null; then
    pacman -Syu --noconfirm git python3 python3-pip iptables-persistent > /dev/null
else
    print_message "无法确定操作系统的包管理器，请手动安装" "$RED"
    exit 1
fi
print_message "git python pip 安装完成" "$GREEN"

PIP_BREAK_SYSTEM_PACKAGES=1 pip3 install -r ./requirements.txt



ladder_args=()
if [[ $non_interactive == true ]]; then
    ladder_args+=("--password=$password")
else
    read -p "Enter the DNS Full Name(aaa.bbb.ccc): " DNS_FULL_NAME
fi

if [ -z "$DNS_FULL_NAME" ]; then
    print_message "DNS Full Name is empty" "$RED"
    exit 1
fi

python3 ./ladder.py "--dns_name=$DNS_FULL_NAME" "${ladder_args[@]}" || exit $?

docker run --rm --name certbot --net=host \
    -v "/etc/letsencrypt:/etc/letsencrypt" \
    -v "/var/lib/letsencrypt:/var/lib/letsencrypt" \
    -v "./.dns_token:/.token" \
    certbot/dns-cloudflare certonly \
    --non-interactive \
    --agree-tos \
    --register-unsafely-without-email \
    --dns-cloudflare \
    --dns-cloudflare-credentials /.token \
    --dns-cloudflare-propagation-seconds 30 \
    -d "genshin-v4-${DNS_FULL_NAME}"

docker run --rm --name certbot --net=host \
    -v "/etc/letsencrypt:/etc/letsencrypt" \
    -v "/var/lib/letsencrypt:/var/lib/letsencrypt" \
    -v "./.dns_token:/.token" \
    certbot/dns-cloudflare certonly \
    --non-interactive \
    --agree-tos \
    --register-unsafely-without-email \
    --dns-cloudflare \
    --dns-cloudflare-credentials /.token \
    --dns-cloudflare-propagation-seconds 30 \
    -d "cdn-genshin-v4-${DNS_FULL_NAME}"

python3 ./network_tuning.py --apply || print_message "Network tuning failed, continuing deployment" "$YELLOW"

# Enable trojan and v2ray and nginx in docker-compose.yml
docker compose up -d

# To renew certificates
#docker run -it --rm --net=host --name certbot \
#    -v "/etc/letsencrypt:/etc/letsencrypt" \
#    -v "/var/lib/letsencrypt:/var/lib/letsencrypt" \
#    -v "./.dns_token:/.token" \
#    certbot/dns-cloudflare renew \
#    --dns-cloudflare-credentials /.token

rm ./.dns_token

# Monitor Sevice
cp ./ladder-monitor.service /etc/systemd/system/
systemctl enable ladder-monitor
systemctl start ladder-monitor
