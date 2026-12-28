# ladder

## Linux 网络调优

首次部署用 `start.sh`，日常更新用 `update.py`。两个入口都在启动或重建容器前调用
`network_tuning.py --apply`，无需修改原有命令行和 Ansible 参数。调优失败会报告错误，
主流程继续。独立执行时可根据退出码判断是否出错。

在仓库根目录运行以下命令。检查和预览不写文件，也不加载模块。

```bash
python3 network_tuning.py --check
python3 network_tuning.py --dry-run
sudo python3 network_tuning.py --apply
sudo python3 network_tuning.py --rollback
```

| 项目 | 策略 |
| --- | --- |
| TCP 拥塞控制 | 从 cubic 或 reno 切换到内核自带的 bbr，必要时尝试加载 tcp_bbr。保留自定义算法 |
| 默认队列 | 从 fq_codel 或 pfifo_fast 切换到 fq，不替换现有网卡队列 |
| rmem_max、wmem_max | 各至少 16 MiB，作用于全机套接字申请上限 |
| tcp_rmem、tcp_wmem | 第三个值至少 32 MiB，保留最小值和默认值 |
| tcp_mtu_probing | 0 调到 1，保留 2，不改网卡 MTU |

缺失的键和不可用的算法会跳过。预览中的 PROBE 表示应用时才会检查模块能否加载。
不安装内核，不改 QUIC 窗口、IPv6 或防火墙。新默认值主要影响新连接，单独应用时不会重启服务。

### 持久化与回滚

配置写入 `/etc/sysctl.d/99-zz-ladder-network.conf`，仅写入本模块管理的键。
保留同目录的 `99-zz-ladder-bbr.conf` 和 `99-zz-ladder-buffers.conf`，相同设置不重复写入。
不全局重载 sysctl。重启后如有其他系统配置覆盖，可用 `--check` 核对。

最近一次实际变更前的值和原配置保存在 `/etc/sysctl.d/.ladder-network-backup.json`。
重复执行无变化时保留备份。写入或读回失败会尝试恢复本次更改。
`--rollback` 只回退最近一次变更，保留已加载的内核模块。遇到外部修改会停止回滚，
请先检查差异。后续部署仍会重新执行调优。

本地测试用 `python3 -m unittest discover -s tests -v`，无需生产凭据。
