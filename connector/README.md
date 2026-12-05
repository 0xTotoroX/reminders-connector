# 共享提醒事项连接器

在 Volair 启用「待办」模块，进入待办页并点击「打开连接器」。在随包提供的连接器窗口点击「连接」，并允许访问 Apple 提醒事项。安装完成后，在待办页查看和编辑提醒事项。

要实时同步事项所在的分区，在「选择提醒事项分区目录」窗口确认预选的 `Stores`，点击「允许读取」。只读授权保存在这台 Mac。跳过时待办仍可读写。需要补授时，重新打开连接器，点击「连接」或「重新检查」。

终端入口可复制到已经加入 PATH 的本机目录，例如 `install -m 755 bin/rem ~/.local/bin/rem`。用 `rem --help` 查看命令，`rem tree --include-items` 读群组与事项，`rem add --help` 查看新增选项。创建未收到回执时，使用原 `--request-id` 重试；如显示结果待确认，先在 Apple 提醒事项核对。

连接记录、临时请求和写入回执保存在当前用户的私有本机目录。安装与更新复用已有连接记录，请通过安装窗口执行。系统提供实时顺序时，读取系统的清单和事项排序。实时分区归属取决于 macOS 是否允许读取该数据，系统暂时拒绝时把上次已知的归属标为缓存。

从 build 10 开始，Palboo 可通过连接器核对 Apple 的删除标记，也可按任务清单设置删除完全空的分区。分区内的已完成事项和子事项也计入检查；无法实时读取归属时保留分区。

## 构建

从仓库根目录使用 `python3 -B -m connector.build --runtime <已核验的 Apple 芯片 Python 运行时目录> --intel-runtime <已核验的 Intel Python 运行时目录> --hierarchy-app <双架构签名的 Reminders Editor.app> --sign <Apple 签名身份> --output <RemindersConnector.zip>`。正式发行将此包作为 `VORSMATE_REMINDERS_CONNECTOR_ARCHIVE` 传入。单架构验收仍可使用 `--runtime`，或用 `--python-archive` 配合 `--sha256` 校验运行时归档。Swift 主程序支持 macOS 14 以上的 arm64 和 x86_64。

层级助手源自 [RemCTL 2.6.0](https://github.com/viticci/remctl/tree/554e6715d236ba0f33ef3a1fb9ffcb99017cbf38)。指定上游版本后应用 `hierarchy/remctl-private.patch`，在当前仓库的 `connector/hierarchy` 头文件目录下编译 `remctl-private.m`，链接 Foundation、AppKit、EventKit 和 ReminderKit。应用入口启用 `REMINDERS_EDITOR_APP=1`，使用 `hierarchy/reminders-editor-app.entitlements` 签名。许可保存在 `hierarchy/RemCTL-LICENSE.txt`，构建时随包分发。构建脚本同时签名沙盒内的分区读取助手。
