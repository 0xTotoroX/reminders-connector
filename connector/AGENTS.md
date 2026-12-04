# 共享提醒事项连接器

父级见 [项目地图](../AGENTS.md)。连接器在当前用户会话独立运行，Volair、Palboo 和 `rem` 都使用本机回环接口。读写由同一 Apple EventKit 助手执行，层级读取补充群组、清单、分区和排序。

| 路径 | 职责 |
| --- | --- |
| `native/Setup.swift`、`native/Store.swift` | 用户授权、原始事项身份、部分字段写入与系统回读 |
| `native/ReminderLayout.h`、`native/ReminderLayout.m` | 在同一授权进程中读取 macOS 提供的实时 iCloud 群组、清单、分区名称与顺序 |
| `server.py`、`backend.py` | 受配对保护的本机服务、写前核对、去重与数据投影 |
| `hierarchy/` | 层级助手补丁、只读层级回退和第三方许可 |
| `installer.py`、`build.py` | 独立安装、恢复、签名与运行时封装 |
| `client.py`、`cli.py`、`../bin/rem` | 同一连接器的终端入口 |
| `test_service.py` | HTTP 合同、冲突和创建回执丢失的替身测试 |

Palboo 本地删除由看板持有远端身份，连接器不会因看板移除而删除 Apple 事项。创建结果不明时，保留原请求标识和待确认结果。修改接口时核对两端、CLI 及 [安装说明](README.md)。

实时排序使用系统回读的列表和事项标识。系统未提供排序时保留原层级回退。分区归属的实时标记取决于读到的归属数据。
