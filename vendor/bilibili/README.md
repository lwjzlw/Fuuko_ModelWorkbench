# B 站扫码二维码

固定使用 `qrcode==8.2`（BSD；许可证、安装元数据和 RECORD 随包保留）。来源：https://github.com/lincolnloop/python-qrcode 。仅调用纯 Python 的 QRCode/get_matrix，在本机生成二维码；PNG 编码用标准库，不引入 Pillow、不访问第三方二维码服务。

复现：`python -m pip install --no-deps --only-binary=:all: --target vendor/bilibili qrcode==8.2`。2026-11-27 安装，未改全局环境。安装生成的 `bin/qr.exe` 含本机解释器路径且本功能不用，分发前已移除；其安装记录仍保留供核对。
