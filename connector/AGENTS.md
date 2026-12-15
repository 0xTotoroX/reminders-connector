# 共享提醒事项连接器

父级见 [项目地图](../AGENTS.md)。连接器在当前用户会话独立运行，Volair、Palboo 和 `rem` 都使用本机回环接口。读写由同一 Apple EventKit 助手执行，层级读取补充群组、清单、分区和排序。

| 路径 | 职责 |
| --- | --- |
| `native/ReminderItems.inc` | 复用 ReminderLayout 的私有框架入口，独立投影图片、父子关系和顺序，核对原状态后保存并用新实例回读 |
| `native/ReminderItemsTests.m`、`test_native_items.py` | 以替身对象验证各项私有接口缺失时的隔离，不访问用户数据 |
| `native/Setup.swift`、`native/Store.swift` | 用户授权、原始事项身份、部分字段写入与系统回读 |
| `native/ReminderLayout.h`、`native/ReminderLayout.m` | 在同一授权进程中读取 macOS 提供的实时 iCloud 群组、清单、分区名称与顺序 |
| `server.py`、`backend.py` | 受配对保护的本机服务、写前核对、去重与数据投影 |
| `hierarchy_edits.py`、`test_hierarchy_edits.py` | 按稳定身份编辑群组名称、列表及分区，创建回执持久化，验证回读、目标群组及删除保护 |
| `hierarchy/` | 层级助手补丁、分区只读助手、系统层级回退和第三方许可 |
| `installer.py`、`build.py` | 安装独立后台、可选目录授权、恢复、签名、构建号防降级与两个应用共用的双架构包 |
| `client.py`、`cli.py`、`../bin/rem` | 同一连接器的终端入口 |
| `test_service.py` | HTTP 合同、冲突和创建回执丢失的替身测试 |
| `test_installer.py` | 已有新版本复用、拒绝降级和签名不符的安装测试 |

Palboo 本地删除由看板持有远端身份，显式双端删除从 build 9 使用 `deleteBoth`，写前在同一 EventKit 助手核对原列表、身份与同步字段；原有本地移除继续只写本地。创建结果不明时，保留原请求标识和待确认结果。修改接口时核对两端、CLI 及 [接口说明](README.md)。

build 10 提供 verifiedDeletions 与 pruneEmptySection。仅返回请求范围内有 Apple 删除标记的身份对。清理前实时回读分区与成员，并在可写原列表核对事项集合。

build 14 在完整且未过滤的实时原生目录中提供 `empty_group_ids`，按原生列表及子群组确认占用。`pruneEmptyGroup` 在授权助手内按群组 UUID 和原名称重验，再次核对下属列表和群组，保存后使用新 store 回读。查询失败时保留目录；重试遇到已确认不存在的群组返回同一 ID。

build 11 的 `editHierarchy` 在同一登录服务串行处理。原生助手写前核对当前账户、父列表、名称与可写性。新列表与群组一次保存；分区仅删除分区对象。创建预留 UUID，回执丢失后仅回读该 UUID。接口字段与群组的三种选择见[接口说明](README.md)。

build 15 的 `pruneList` 需客户端提供完整的已完成事项 ID，原生助手核对列表内各事项及子事项仍为已完成，并确认成员集合相同。写入后回读列表身份，确认已删除才返回回执。

build 16 的 `createGroup` 使用参考列表定位可写 iCloud 账户，预留群组 UUID 并按原请求 ID 恢复回执。`deleteGroup` 先确认目标与参考列表属于同一账户，再沿用空群组删除及回读。

build 18 的独立请求沿用配对和系统授权。原生助手只接受 EventKit 复核过的事项与列表，读取不占用基础写队列，版本不符时不提交。参见[原生事项接入](../NATIVE-TASKS.md)。

实时排序使用系统回读的列表和事项标识。系统未提供排序时保留原层级回退。独立或随包的连接器由用户点「连接」后，以独立签名身份请求提醒事项权限并安装后台。安装窗口可请求单独授权分区读取助手，只读范围为提醒事项的 Stores 目录。只读书签保存在该助手的本机沙盒，后台重启后可重新打开。取消或权限失效时仍可读写待办，并按实际读取结果标注分区归属是否实时。
