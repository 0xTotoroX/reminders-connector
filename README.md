# Reminders Connector

Reminders Connector 负责 macOS 上 Apple 提醒事项的访问和同步。Palboo、Volair 和可选的 `rem` 命令共同发现当前用户的一个登录服务。服务安装到当前用户的 Application Support，随用户登录启动。两个客户端的安装、升级或卸载都与该服务独立。

从 1.4.0（build 18）开始，Palboo 与 Volair 可以按当前 Mac 的支持情况同步图片附件、子任务和同级顺序。图片只在查看或拖入聊天时读取。旧版应用仍可使用原有接口。详见[接入方案](NATIVE-TASKS.md)。

## 安装与升级

打开 Palboo「设置 → 功能 → 任务清单」的授权入口、Volair 待办页的连接器入口，或者解压独立签名 ZIP 并在 Finder 打开 `Reminders Connector.app`。点击「连接」，按 macOS 提示授权，再回应用刷新。需要实时分区归属时，按连接器提示选择提醒事项的 `Stores` 目录。

安装器检查已有签名应用和运行服务的构建号。已有同版本或更新的健康服务时复用。升级使用原应用身份、登录服务、连接记录和回执。启动或读取验证失败时还原旧版。连接器可以通过自己发布的签名 ZIP 单独更新。

## 版本

面向用户的版本与 Git 标签使用语义化版本。例如 `1.0.0` 与 `v1.0.0`。兼容修复递增补丁号，兼容功能递增次版本号，破坏接口兼容性的更新递增主版本号。接口版本由健康检查的 `protocolVersion` 单独声明。

内部构建号始终递增，安装器按它判定升级顺序。首次独立发行是 `1.0.0`，沿用此前序列递增至构建号 13。已发布版本的 ZIP 与校验值固定，后续更新创建新版本。版本号与构建号均可从健康检查读取。

发行 ZIP 保留现有签名身份以复用授权。首个发行包有 Apple Development 签名，未经过 Apple 公证。

## 构建与交付

在 macOS 14 以上准备经过核验的 arm64 与 x86_64 Python 独立运行时、双架构的签名层级助手和同一 Apple 签名身份。层级助手源码、固定的上游修订和签名要求见[构建及接口说明](connector/README.md#构建)。

```sh
python3 -B -m connector.build \
  --runtime /path/to/arm64-runtime \
  --intel-runtime /path/to/x86_64-runtime \
  --hierarchy-app '/path/to/Reminders Editor.app' \
  --sign 'Apple 签名身份' \
  --output dist/RemindersConnector.zip
```

构建并验证签名后，ZIP 旁生成 `RemindersConnector.json`，记录版本、构建号与 SHA-256。独立交付时保存本次源码修订、ZIP 和记录。把同一个 ZIP 和记录交给两个应用。应用的发布锁应与记录一致。日常本机构建可以从同级 `reminders-connector/dist` 读取，隔离工作区和发行构建可通过 `REMINDERS_CONNECTOR_ARCHIVE` 指定同一个 ZIP。两款应用在打包前验签并核对发布锁。

已具备经过审核的旧版双架构连接器时，可从它的 `Contents/Resources/engine` 取得相同架构的 Python 运行时和签名层级助手作为构建输入。验证其应用签名，并保留运行时及助手的许可证。

```sh
python3 -B -m unittest discover
shasum -a 256 dist/RemindersConnector.zip
```

ZIP 内应有同一个 `local.reminders-connector.app` 身份。验收客户端安装时先检查包内签名和构建号，再用「连接」启动。用 `/api/health` 核对 `connectorBuild` 和 `remindersAuthorized`。如有旧服务，确认两端都发现同一后台。更多读写和命令行用法见[连接器接口](connector/README.md)。
