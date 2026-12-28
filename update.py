from ladder import get_configs, XrayConfig, print_green, print_red, Hy2Config, NICManager, get_cloudflare_token, create_dns_file, get_stats_token, EnvManager, NginxConfig
import argparse
import os
import json
import getpass
import shlex
import subprocess
import sys


def get_args():
    """
    Get arguments from command line
    Arg List:
    -p, --password: The password
    -d, --dns_name: The DNS name
    :return: args
    """
    arg_parser = argparse.ArgumentParser()
    arg_parser.add_argument("-p", "--password", type=str, help="The password")
    arg_parser.add_argument("-d", "--dns_name", type=str, help="The DNS name")
    args = arg_parser.parse_args()
    return args


def read_missing_args(args):
    if not args.dns_name:
        args.dns_name = input("Enter the DNS Full Name(aaa.bbb.ccc): ")

    if not args.password:
        args.password = getpass.getpass("Please input the password:")

    return args


def is_root():
    return os.geteuid() == 0


def update_systemctl():
    # cp ./ladder-monitor.service to /etc/systemd/system/
    os.system("cp ./ladder-monitor.service /etc/systemd/system/")
    os.system("systemctl daemon-reload")
    os.system("systemctl restart ladder-monitor")
    print_green("Update systemctl successfully!")
    return

def restart_docker_compose():
    # check file "docker-compose.yml" exists
    if not os.path.exists("./docker-compose.yml"):
        print_red("docker-compose.yml not exists!")
        return
    else:
        # Check it command "docker-compose" exists
        if os.system("which docker-compose") != 0:
            os.system("docker compose down")
            os.system("docker compose up -d")
            print_green("Restart docker-compose successfully!")
        else:
            os.system("docker-compose down")
            os.system("docker-compose up -d")
            print_green("Restart docker-compose successfully!")


def update_configs(password: str, dns_name: str):
    xray_template, user_dict = get_configs(password)
    xray_config_manager = XrayConfig(json.loads(xray_template))

    xray_name = "genshin-v4-" + dns_name
    cdn_name = "cdn-genshin-v4-" + dns_name

    xray_config_manager.update_xray_config(xray_name, cdn_name, user_dict)
    xray_config_manager.save_xray_config("./vless_config.json")

    nginx_config = NginxConfig("./nginx.conf")
    nginx_config.update_nginx_config(xray_name, cdn_name, xray_config_manager.get_inner_xhttp_port())
    nginx_config.save_nginx_config("./nginx.generated.conf")

    hy2_config = Hy2Config("./hy2_config.yaml")
    hy2_config.update_hy2_config(xray_name, user_dict)
    hy2_config.save_hy2_config("./hy2_config.generated.yaml")

    nic_manager = NICManager()
    nic_manager.update_iptables_nat_rule()
    nic_manager.save_iptables_nat_rule()

    print_green("Update configs successfully!")


class CertificateUpdate:
    def __init__(self, password: str, dns_name: str, dns_file: str = "./.dns_token"):
        self.dns_file = dns_file
        self.password = password
        self.dns_name = dns_name

    def check_file_exist(self, file_name):
        return os.path.exists(file_name)

    def renewal_cert_names(self):
        return [
            f"genshin-v4-{self.dns_name}",
            f"cdn-genshin-v4-{self.dns_name}",
        ]

    def update_certificate(self):

        dns_token, _ = get_cloudflare_token(self.password)
        create_dns_file(dns_token, self.dns_file)

        try:
            for cert_name in self.renewal_cert_names():
                commands = [
                    "docker run --rm --net=host --name certbot",
                    "-v '/etc/letsencrypt:/etc/letsencrypt'",
                    "-v '/var/lib/letsencrypt:/var/lib/letsencrypt'",
                    f"-v {shlex.quote(self.dns_file)}:/.token",
                    "certbot/dns-cloudflare renew",
                    "--non-interactive",
                    "--no-random-sleep-on-renew",
                    f"--cert-name {shlex.quote(cert_name)}",
                    "--dns-cloudflare-credentials /.token"
                ]
                result = os.system(" ".join(commands))
                if result != 0:
                    print_red(f"Renew certificate {cert_name} failed!")
        finally:
            if os.path.exists(self.dns_file):
                os.remove(self.dns_file)


if __name__ == "__main__":
    args = read_missing_args(get_args())
    password = args.password
    dns_name = args.dns_name

    if not is_root():
        print_red("Please run this script as root!")
        exit(1)

    update_configs(password, dns_name)
    certificate_manager = CertificateUpdate(password, dns_name)
    certificate_manager.update_certificate()
    if subprocess.call([sys.executable, "./network_tuning.py", "--apply"]):
        print_red("Network tuning failed, continuing deployment")
    restart_docker_compose()

    stats_token = get_stats_token(password)
    env_manager = EnvManager()
    env_manager.update_env_file(stats_token)

    update_systemctl()

    print_green("All done!")
