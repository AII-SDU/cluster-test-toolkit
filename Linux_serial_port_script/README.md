# Linux 串口连接与时间戳打印

`usb_serial.py` 用于查看设备启动日志、操作串口控制台，以及记录 Linux 主机收到串口数据的时间。

## 安装与连接

需要 Python 3.8+ 和 pySerial 3.3+。在 Ubuntu 或 Debian 上可用以下命令安装依赖。

```bash
sudo apt install python3-serial
```

在本目录运行以下命令，先列出 USB 串口，再将示例中的 `/dev/ttyUSB0` 换成目标设备的路径。

```bash
python3 usb_serial.py list
python3 usb_serial.py read --port /dev/ttyUSB0 --baud 115200 --timestamp
```

默认使用 115200 波特、8 个数据位、无校验、1 个停止位（8N1），按 UTF-8 解码。按 `Ctrl+C` 退出。如果连接了多个同型号的转接器，可使用 `list` 显示的 `/dev/serial/by-path/` 完整路径，按 USB 插口区分设备。

加上 `--timestamp` 后，终端会在每行开头打印本机接收时间，包含微秒和时区偏移。

```text
[2026-12-02 10:30:00.123456+08:00] Booting Linux
[2026-12-02 10:30:06.350421+08:00] login:
```

脚本每次读取一批数据后取一次时间，同一批中开始的多行可能共用时间戳。跨批次的行只加一次前缀，未换行的登录提示也会立即显示。去掉 `--timestamp` 可隐藏时间戳。

## 交互模式

默认只接收数据。需要登录或输入命令时，启用 `--interactive`，键盘输入会实时发送到设备。

```bash
python3 usb_serial.py read --port /dev/ttyUSB0 --timestamp --interactive
```

回车默认发送 CR，可用 `--eol LF` 或 `--eol CRLF` 调整。通过 SSH 直接执行交互命令时，用 `ssh -t` 分配终端。

## 保存日志

下面的命令采集 60 秒，在终端显示日志，同时将带时间戳的文本追加到 `console.log`，将原始字节追加到 `console.bin`。

```bash
python3 usb_serial.py read --port /dev/ttyUSB0 --timestamp \
  --duration 60 --output console.bin | tee -a console.log
```

省略 `--duration 60` 可持续采集。只需要文本时可去掉 `--output console.bin`。如需计算接收间隔，可加上 `--events events.jsonl`，记录 UTC 时间和单调时钟值 `monotonic_ns`。事件文件必须使用新文件名。

## 常见问题

- **权限不足**。用 `ls -l /dev/ttyUSB0` 查看设备所属组。若为 `dialout`，可执行 `sudo usermod -aG dialout "$USER"`，注销后重新登录。
- **没有输出**。确认串口路径和波特率，检查设备是否正在发送数据。若设备在等待输入，可在交互模式下按回车。
- **输出乱码**。核对两端的串口参数，按需使用 `--encoding gbk` 切换编码，或用 `--hex` 查看原始字节的十六进制表示。

运行 `python3 usb_serial.py read --help` 查看完整参数。
