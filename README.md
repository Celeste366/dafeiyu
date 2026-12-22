<div align="center">

<img src="web/ui-icon.png" width="112" alt="大肥鱼">

# 大肥鱼

**住在 QQ 群里的群友，不是客服。**

她有自己的作息、脾气和记性。想说才说，困了就睡，会跟你抬杠，也会改主意。

[装起来](#装起来) · [她会什么](#她会什么) · [安全](SECURITY.md) · [配置说明](docs/CONFIG.md)

![macOS](https://img.shields.io/badge/macOS-Apple_Silicon-1d3566)
![Python](https://img.shields.io/badge/Python-3.11%2B-2566b4)
![依赖](https://img.shields.io/badge/Python_依赖-0-2f7fc9)
![许可](https://img.shields.io/badge/代码-MIT-5aa3da)

<img src="docs/images/home.jpg" alt="工作台首页：她站在夜里的海面上，正在闲聊">

<sub>截图都是合成数据，没有真实聊天。</sub>

</div>

## 她会什么

**像群友一样说话。** 她先看群里在聊什么，再决定要不要开口。没人叫她时，大多数时候只是看着。每条消息她为什么说、为什么没说，都能点开看。

<img src="docs/images/chat.jpg" alt="群聊页面">

**有自己的一天。** 睡觉、专注、休息、闲聊，各有时段。她的表情和首页的天色跟着变。

**记得住人和事。** 每天写日记，记得答应过什么，跟每个人的熟悉程度分开算。各群的记忆分开存。

| 作息 | 日记 |
| --- | --- |
| <img src="docs/images/rhythm.jpg" alt="作息页面"> | <img src="docs/images/memory.jpg" alt="记忆页面"> |

**会给自己写工具。** 缺个小工具，她能自己写、自己测，过了才用。她也能改自己的代码，新版出问题会自动退回。这些都关在 [macOS 沙盒](SECURITY.md) 里，碰不到你桌面上的文件。

**手机上也能管。** 同一个 WiFi 下扫码配对，添加到主屏幕就像一个 App。

<p align="center">
<img src="docs/images/m-home.jpg" width="30%" alt="手机首页">
<img src="docs/images/m-chat.jpg" width="30%" alt="手机聊天页">
<img src="docs/images/m-her.jpg" width="30%" alt="手机上她的页面">
</p>

## 先看看

不用接 QQ，也不用模型密钥：

```sh
git clone https://github.com/Dream-of-July/dafeiyu.git
cd dafeiyu
python3 scripts/ui_preview.py --port 8000 --scenario live
```

打开 <http://127.0.0.1:8000>。这里全是合成数据，按钮不会真的生效。

## 装起来

**你需要**

- 一台 Mac，和从 [python.org](https://www.python.org/downloads/) 或 Homebrew 装的 Python 3.11 以上。沙盒里用不了 pyenv、uv 和 conda 的 Python
- 一个给她用的 QQ 小号，已经在一个支持 **OneBot 11 正向 WebSocket** 的程序里登录
- 一条模型线路：ChatGPT 订阅、API 密钥，或兼容 OpenAI 接口的本机地址
- 用 ChatGPT 订阅，或想让她改自己的代码，还要 Node.js 22 以上

> [!WARNING]
> OneBot 类程序都不是腾讯官方的，用它登录可能导致封号。请用小号，后果自负。
>
> 开发时用的是 SnowLuma 2.2.1，它的上游已经停止公开。其他 OneBot 11 实现**没有实测过**，欢迎告诉我你的结果。
>
> 默认带的是 40 个通用动作：聊天、看群资料和记录、戳一戳、群管理都有。表情回应、精华、群文件、群公告、QQ 空间这些扩展动作要[另外生成](NOTICE.md)。

**三步**

1. 双击 `Setup.command`，按提示填她的 QQ、你的 QQ、要去的群和连接地址。
2. 双击 `Install.command`。
3. 工作台会自己打开：<http://127.0.0.1:18765>。在「设置 → 模型」里连上模型，她就开始看群了。

| 文件 | 用途 |
| --- | --- |
| `Open.command` | 打开工作台 |
| `Stop.command` | 停下她，数据留着 |
| `Rollback.command` | 退回上一个版本 |

数据都在 `~/Library/Application Support/ALuo/`，卸载时停下她再删掉这个文件夹。

## 怎么运作

```mermaid
flowchart LR
  QQ["QQ 群"] <--> OB["OneBot 11 程序"]
  subgraph fence["macOS 沙盒"]
    ENG["看群、判断、记忆"] <--> WEB["工作台"]
    ENG <--> TOOLS["她写的工具"]
  end
  OB <--> ENG
  ENG <--> M["模型"]
  HELP["沙盒外的小帮手<br>安装、重启、退回"] --- fence
```

运行时只用 Python 标准库，没有第三方包要装。

| 目录 | 内容 |
| --- | --- |
| `luo/` | 她：判断、说话、记忆、作息、工具 |
| `web/` | 工作台和模型网关，没有构建步骤 |
| `mac/` | 安装、沙盒、升级和回退 |
| `tests/` | 测试和合成数据 |

## 还不行的

- 只支持 macOS。
- 名字「大肥鱼」和形象写在代码里，改名要动代码。性格和作息可以在设置里改。
- 语音消息听不了，视频只看得到一部分画面。

## 许可

代码是 [MIT](LICENSE)。角色图片不在内，见 [NOTICE](NOTICE.md)。想帮忙请看 [CONTRIBUTING](CONTRIBUTING.md)。
