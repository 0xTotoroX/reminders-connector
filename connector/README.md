# 共享提醒事项连接器

打开签名的「提醒事项连接器」，点击「连接」，并允许访问 Apple 提醒事项。安装完成后，Volair 的待办页和 Palboo 的同步设置从同一后台读取。两端可以分别退出。Palboo 的归档、排序、子任务和本地移除仍保存在看板。

要实时同步事项所在的分区，在「选择提醒事项分区目录」窗口确认预选的 `Stores`，点击「允许读取」。只读授权保存在这台 Mac。跳过时待办仍可读写。需要补授时，重新打开连接器，点击「连接」或「重新检查」。

终端入口可复制到已经加入 PATH 的本机目录，例如 `install -m 755 bin/rem ~/.local/bin/rem`。用 `rem --help` 查看命令，`rem tree --include-items` 读群组与事项，`rem add --help` 查看新增选项。创建未收到回执时，使用原 `--request-id` 重试；如显示结果待确认，先在 Apple 提醒事项核对。

连接记录、临时请求和写入回执保存在当前用户的私有本机目录。安装与更新复用已有连接记录，请通过安装窗口执行。系统提供实时顺序时，读取系统的清单和事项排序。实时分区归属取决于 macOS 是否允许读取该数据，系统暂时拒绝时把上次已知的归属标为缓存。

## 构建

从仓库根目录使用 `python3 -B -m connector.build --python-archive <经核验的 Python 运行时归档> --sha256 <官方 SHA-256> --hierarchy-app <签名的 Reminders Editor.app> --sign <Apple 签名身份> --output <RemindersConnector.zip>`。开发验收也可用 `--runtime` 指向已核验的本机 Python 运行时。运行时与层级助手须匹配目标架构。Swift 主程序支持 macOS 14 以上的 arm64 和 x86_64。

层级助手源自 [RemCTL 2.6.0](https://github.com/viticci/remctl/tree/554e6715d236ba0f33ef3a1fb9ffcb99017cbf38)。指定上游版本后应用 `hierarchy/remctl-private.patch`，在当前仓库的 `connector/hierarchy` 头文件目录下编译 `remctl-private.m`，链接 Foundation、AppKit、EventKit 和 ReminderKit。应用入口启用 `REMINDERS_EDITOR_APP=1`，使用 `hierarchy/reminders-editor-app.entitlements` 签名。许可保存在 `hierarchy/RemCTL-LICENSE.txt`，构建时随包分发。构建脚本同时签名沙盒内的分区读取助手。
