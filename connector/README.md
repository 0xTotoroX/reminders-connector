# 共享提醒事项连接器

在 Palboo 的任务设置、Volair 的待办页或 Finder 打开提醒事项连接器。在连接器窗口点击「连接」，并允许访问 Apple 提醒事项。安装完成后回到相应应用读取或编辑提醒事项。参见[独立项目说明](../README.md)。

要实时同步事项所在的分区，在「选择提醒事项分区目录」窗口确认预选的 `Stores`，点击「允许读取」。只读授权保存在这台 Mac。跳过时待办仍可读写。需要补授时，重新打开连接器，点击「连接」或「重新检查」。

终端入口可复制到已经加入 PATH 的本机目录，例如 `install -m 755 bin/rem ~/.local/bin/rem`。用 `rem --help` 查看命令，`rem tree --include-items` 读群组与事项，`rem add --help` 查看新增选项。创建未收到回执时，使用原 `--request-id` 重试；如显示结果待确认，先在 Apple 提醒事项核对。

连接记录、临时请求和写入回执保存在当前用户的私有本机目录。安装与更新复用已有连接记录，请通过安装窗口执行。系统提供实时顺序时，读取系统的清单和事项排序。实时分区归属取决于 macOS 是否允许读取该数据，系统暂时拒绝时把上次已知的归属标为缓存。

从 build 10 开始，Palboo 可通过连接器核对 Apple 的删除标记，也可按任务清单设置删除完全空的分区。分区内的已完成事项和子事项也计入检查；无法实时读取归属时保留分区。

## 列表与分区编辑（build 11）

已配对客户端向 `POST /api/reminders/sync` 发送 `op: "editHierarchy"`。每次都传 `action` 和稳定的 `listId`。创建列表时，`listId` 指同一账户中的参考列表。其余操作使用实际目标列表。

| action | 另需字段 |
| --- | --- |
| `createList` | `title`、`requestId`，可选 `targetGroupId` |
| `renameList` | `expectedTitle`、`title` |
| `deleteList` | `expectedTitle` |
| `pruneList`（build 15 起） | `expectedTitle`、`expectedCompletedIds`（完整的已完成事项 ID 数组） |
| `createSection` | `title`、`requestId` |
| `renameSection` | `sectionId`、`expectedTitle`、`title` |
| `deleteSection` | `sectionId`、`expectedTitle` |
| `renameGroup`（build 12 起） | `groupId`、`expectedTitle`、`title`，`listId` 为同账户可写参考列表 |
| `createGroup`（build 16 起） | `title`、`requestId`，`listId` 为同账户可写 iCloud 参考列表 |
| `deleteGroup`（build 16 起） | `groupId`、`expectedTitle`，`listId` 为同账户可写参考列表 |

新列表省略 `targetGroupId` 时沿用参考列表的群组，显式传 `null` 时放在账户顶层。传群组 UUID 时可选该账户的任意现有群组，包括空群组。名称在原位置按原值核对，保存后按 ID 回读，成功返回 `{"id":"…"}`。同一创建请求重试使用原 `requestId`。

新群组放在参考列表所属 iCloud 账户的顶层。删除群组会再次核对原名称、所属账户、下属列表和子群组，只删除确认完全为空的群组。

常规删除列表会计入已完成和嵌套事项。`pruneList` 供已启用清理完成记录的客户端使用。原生写入前按原列表逐项确认身份与完成状态，含子事项，拒绝存在子列表、未完成事项或成员发生变化的请求。确认列表已消失后返回删除回执。删除分区时，里面还有事项或无法核实归属，界面会提示先移出事项。业务冲突返回 HTTP 409，`error` 字段可直接显示。

从 1.1.0 起，未筛选的树有实时原生目录时返回 `empty_group_ids`。被 EventKit 投影省略的列表和子群组也视为占用。已配对客户端可在 `POST /api/reminders/sync` 传入 `op: "pruneEmptyGroup"`、`groupId` 和 `expectedTitle`。授权助手重新核对 iCloud 群组的身份、原名称及下属列表和群组，确认删除后返回 `{"id":"…"}`。重试时若群组已确认消失，返回同一 ID。

## 图片、原生子任务和同级排序（build 18）

通过原有配对访问 `POST /api/reminders/native`。使用系统返回的事项和列表 ID，响应字典采用小写 UUID。无论哪个可选字段缺失，基础 `tree`、`sync` 和 `items` 接口继续独立工作。

| action | 参数与结果 |
| --- | --- |
| read | `listIds` 每次最多 256 个。每个列表可以返回 `images`（事项到图片 ID 数组）、`parents`（根项对应空串）、`order`、`version` 和各写入能力标记 |
| image | `id`、`listId`、`imageId`。默认返回最长边 480 像素的 PNG 预览。传 `original: true` 读取原图，返回 `mime` 与 Base64 `data`。超过 32 MB 或尚未下载时保留附件 |
| addImage / removeImage | `id`、`listId`、`expectedImages`。新增传 Base64 `data`，单图最多 8 MB。移除只传目标 `imageId`，保留其余图片 |
| parent | `id`、`listId`、`expectedVersion` 与 `parentId`。空串提升至根层，非空表示同列表内的父项 |
| move | `id`、`listId`、`expectedVersion`、`anchorId` 和布尔值 `after`。在同级参照项之前或之后插入 |

写入成功返回 `verified` 和新的 `list`。409 时重新读取目标。超时或 503 后先确认 Apple 实际结果，避免重复新增。写入不接收客户端路径，不覆盖其他附件，不修改授权。

## 构建

从仓库根目录使用 `python3 -B -m connector.build --runtime <已核验的 Apple 芯片 Python 运行时目录> --intel-runtime <已核验的 Intel Python 运行时目录> --hierarchy-app <双架构签名的 Reminders Editor.app> --sign <Apple 签名身份> --output <RemindersConnector.zip>`。正式发行将同一个 ZIP 作为 `REMINDERS_CONNECTOR_ARCHIVE` 传给 Palboo 和 Volair。单架构验收仍可使用 `--runtime`，或用 `--python-archive` 配合 `--sha256` 校验运行时归档。Swift 主程序支持 macOS 14 以上的 arm64 和 x86_64。

层级助手源自 [RemCTL 2.6.0](https://github.com/viticci/remctl/tree/554e6715d236ba0f33ef3a1fb9ffcb99017cbf38)。指定上游版本后应用 `hierarchy/remctl-private.patch`，在当前仓库的 `connector/hierarchy` 头文件目录下编译 `remctl-private.m`，链接 Foundation、AppKit、EventKit 和 ReminderKit。应用入口启用 `REMINDERS_EDITOR_APP=1`，使用 `hierarchy/reminders-editor-app.entitlements` 签名。许可保存在 `hierarchy/RemCTL-LICENSE.txt`，构建时随包分发。构建脚本同时签名沙盒内的分区读取助手。
