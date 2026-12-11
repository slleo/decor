# 脚本模板（对应各设备接口）

本目录为**带注释的全功能参考模板**，供编写 `script/<device>/` 下实战脚本时复制删改。

| 文件 | 设备 | 对应驱动 |
|------|------|----------|
| `analyzer_full.json` | Analyzer / CS100M 电化学 | `app/drivers/analyzer.py` |
| `motor_full.json` | 深水电机 | `app/drivers/motor.py` |
| `relay_full.json` | 32 路继电器 | `app/drivers/relay.py` |
| `ctd_full.json` | AML CTD | `app/drivers/ctd.py` |

## 语法说明

- 支持 JSONC：行注释 `//`、块注释 `/* … */`、对象/数组末尾多余逗号可忽略。
- 通用字段：`version`、`name`、`device`、`description`（描述不参与执行）、`steps`。
- 任一步骤可设 `"skip": true` 跳过（模板里大量备用步骤靠此开关）。
- 通用步骤（任意 device）：
  - `{ "op": "delay_s", "value": 1.0 }` 等待秒
  - `{ "op": "log", "message": "…" }` 写入界面/日志

## 执行前注意

1. 目标设备须已在主界面连接成功。
2. 模板中「默认启用」的步骤 intentionally 较短，便于联调；长实验步骤默认 `skip: true`，去掉后即可启用。
3. 脚本页可刷新目录看到 `template/*.json`；执行前请先「校验」。
