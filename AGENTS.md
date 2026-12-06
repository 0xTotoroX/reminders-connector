# Reminders Connector

Apple 提醒事项连接器采用 Swift、Objective-C 与 Python，按当前 Mac 用户部署一个服务。保留现有包标识、签名要求、登录服务、授权和数据目录。代码与应用各自构建和发版。

- [connector 模块](connector/AGENTS.md)维护 macOS 授权、事项与目录读写、共享服务、安装及测试。
- [bin/rem](bin/rem)是已安装服务的可选命令行入口。
- [README](README.md)记录独立构建、安装、验收和消费者升级流程。

测试使用隔离的替身服务。安装、真实数据写入和向外分发须有本次授权。
