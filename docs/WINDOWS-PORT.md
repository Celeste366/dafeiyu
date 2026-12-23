# Windows 1.1 原生适配

这是测试版。自动检查都在 GitHub 的 Windows Server 2025 上跑，还没有在 Windows 10 或 11 的真实电脑上验收。后续改动请从最新的 `main` 开新分支。

## 安装和首次设置

Windows CI 的原生安装检查通过后会上传 `Dafeiyu-Windows-x64`。完整解压后运行 `Install-Dafeiyu.cmd`。安装包自带 x64 CPython 标准库、Node.js 22 和 IANA 时区数据，普通用户无需安装 Python、WSL2、Docker 或额外的 Python 包。构建机的 Python 来自 GitHub Actions 的 `actions/setup-python`，时区文件来自构建环境已有的 `tzdata`。网关运行时来自 `actions/setup-node` 的官方 Windows Node.js 22。

默认安装在 `%LOCALAPPDATA%\Dafeiyu`。双击 `Dafeiyu.lnk` 后按提示填写主人 QQ 号、机器人 QQ 号、授权群、OneBot 11 的本机 WebSocket 地址，以及 OpenAI、Anthropic、本机模型或兼容的 HTTPS 模型接口，或 ChatGPT 订阅。确认已停止旧端发送后再开始。工作台使用 `http://127.0.0.1:8000/`。

凭据输入不会显示在屏幕上。Windows 使用当前用户的 DPAPI 保存密文，运行时通过专用管道读取。更换连接配置时先停止工作台，再运行 `Manage-Dafeiyu.cmd setup`。

选择「ChatGPT 订阅」后，打开「设置 → 模型 → 登录 ChatGPT」。返回工作台后即可使用订阅线路。登录回调只在 `127.0.0.1:18766` 接收，凭据在当前用户的 DPAPI 凭据库中保存。订阅网关拥有单独的 AppContainer，通过管道向管理进程请求限定的 HTTPS 连接。订阅不可用时暂停生成回复。要改用付费接口，请停止工作台并重新运行设置命令。

Windows 工作台会标明暂不支持工具工坊、自我更新、JP2 和动图多帧预览。

## 图片和视频

安装包带有 Windows SDK 构建的小型解码程序，不需要额外的 Python 包。解码器在单独的 AppContainer 里运行，只收到要转换的字节，没有聊天目录和网络权限。TIFF 用 Windows Imaging Component 转成 JPEG。HEIC 和 AVIF 由系统上可用的 Windows 解码器处理，缺少系统扩展时无法预览。标准安装没有 JP2 解码器。

支持的 MP4 等视频通过 Windows Media Foundation 取开头、中段和结尾附近的三张静帧供模型查看。Windows 需要相应的系统媒体功能和解码器。一次最多送入 24 MiB，不处理声音，也不提供 Windows 上的动图多帧拼图。测试使用合成的 TIFF 和 MP4，检查实际安装目录里的解码程序能在 AppContainer 中工作。

## 手机访问

在 Windows 把家庭 Wi-Fi 设为「专用网络」，然后在工作台打开「设置 → 手机」，用同一 Wi-Fi 下的手机扫码。管理进程只在识别到的 Wi-Fi 私有 IPv4 地址上监听 `8003`，只向隔离工作台转交同子网的已接受连接。配对码时效、设备注销、浏览器来源检查、可从手机执行的操作和 macOS 使用同一套规则。网络改变或无法确认身份时暂停访问，设置与配对记录保留。

若系统防火墙阻止连接，请由电脑使用者在专用网络上确认允许访问，安装包不会修改防火墙。自动测试用合成网络状态核对监听限制，并通过 TCP 测试配对和手机接口权限。两台真实设备在同一 Wi-Fi 的扫码流程需要桌面验收。

## 工具工坊与自我更新

工具工坊和自我更新的入口会直接显示「Windows 暂不支持」。需要换版本时用安装包升级或用管理命令回退。已加上安装后隔离验证，原生 CI 会用随包 Python 在独立的 AppContainer 里运行模型路由、QQ 媒体和图片错误提示的离线测试。验证过程只读安装目录，使用空白临时目录，无真实数据，也没有网络代理。它是安装后检查，尚未接进自我更新的补丁、审批和发布流程。

## 管理

在 PowerShell 中可以执行以下命令。

```powershell
$manager = "$env:LOCALAPPDATA\Dafeiyu\Manage-Dafeiyu.cmd"
& $manager status
& $manager stop
& $manager restart
& $manager smoke
& $manager rollback
```

`smoke` 用空白数据目录启动工作台，检查本机 HTTP 和 AppContainer 状态，无需登录 QQ 或接入模型。`startup.log` 和 `probe.log` 在安装目录中记录启动失败的位置。

升级前先停止工作台，完整解压候选版本并运行其中的 `Upgrade-Dafeiyu.cmd`。安装程序先核对文件摘要，再在临时数据目录里试运行。发生启动超时时会报告，保留当前选定版本。新版在启动后的试运行期内退出时，后台会尝试恢复上一版。下载同一版本的原始安装包可尝试修复损坏的文件。CI 包使用 `1.0.<运行编号>`，正式版使用 `1.1.0`。

先停止工作台，再双击 `Uninstall-Dafeiyu.lnk`。卸载保留聊天数据、接入配置和加密凭据，以便在同一目录重装。

## 验收环境

GitHub 托管检查用 Windows Server 2025。原生测试使用临时安装目录和合成账号，在真实工作台与假的 OneBot、假的模型之间测试往返，并检查安装、停止、重启、升级、回退和卸载。隔离用例检查 AppContainer 的文件、网络和进程边界，也检查工作台与工具各自的资源限制。实际通过情况以对应提交的检查结果为准。

媒体测试让安装后的工作台通过 `get_image` 收到合成 PNG，随后核对模型收到的图片和群回复。另一个 AppContainer 用例通过同一套 OneBot 连接发送图片，接收群文件通知和链接，并验证 OneBot 内联返回的文件字节、上传字节与回执。群文件用例覆盖协议往返，工作台目前没有通用的群文件下载入口。

Windows 10 22H2 x64 和 Windows 11 的桌面兼容性需在实际设备上验收。
