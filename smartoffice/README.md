# Smartoffice 代码结构

代码按 Agent 运行模式、任务场景、建筑业务与物理模型、环境接入及运行编排组织。
`agents/common/` 和 `scenarios/common/` 保存各自模块内部的公共机制；`shared/`
保存跨模块工具、执行记录和运行报告；`events/` 保存事件机制及统一执行引擎。

```text
smartoffice/
├── agents/
│   ├── common/                 通用 Agent、消息、工具调用、配置与应用专家封装
│   ├── llm/                    各模式共用的模型客户端
│   └── execution_modes/        可选择的 Agent 运行模式
│       ├── single_agent/       单 Agent 模式
│       │   ├── agent_builder.py 单控制器与应用专家 Agent 的构建
│       │   └── fair_eval.py     单 Agent 公平评估的设备操作前检查
│       ├── multi_agent/        多 Agent 模式
│       │   └── native/         原生主管与房间 Agent 协作实现
│       │       ├── supervisor_agent.py 主管协调、任务委派、事件路由与系统组装
│       │       ├── room_agents.py 房间 Agent、工具范围限制与会话管理
│       │       ├── room_contracts.py 房间委派契约的类型导出
│       │       └── room_resolution.py 房间任务结果与事件的确定性判断
│       └── jev/                Jev Agent、状态快照与工具选项
├── scenarios/
│   ├── common/                 场景基类、注册和动态事件
│   ├── building_tasks/         建筑任务场景，包含 k1315/k1316/k1324/l1/l3
│   └── evaluation/             验收结果、Oracle 匹配和工作流比较
├── cps/
│   ├── apps/                   业务工具、建筑状态、传感器聚合与 Runtime
│   ├── physics/                物理计算、设备效果和模拟观测
│   ├── configs/rooms/          房间、设备和传感器静态配置
│   ├── adapters/               协议接入、点位映射和读数转换
│   └── simulators/             独立 MQTT 传感器模拟程序
├── events/                    事件机制与统一执行编排
│   ├── engine.py              场景初始化、Agent 运行、Oracle 回放与结果评估
│   ├── types.py               建筑事件类型
│   ├── event_queue.py         定时事件队列
│   └── trigger_policy.py      确定性事件分类
├── visualization/             可视化后端、场景保存和实验状态推送
├── shared/                    跨模块工具、执行记录与运行报告
│   ├── workflow.py            通用执行记录
│   ├── artifacts.py           单次运行报告组装、指标汇总与 JSON/JSONL 写入
│   ├── time_manager.py        时间管理
│   ├── tool_utils.py          工具定义、描述和参数处理
│   ├── types.py               工具调用事件捕获与依赖记录
│   ├── type_utils.py          类型辅助
│   └── utils.py               通用兼容辅助
├── __init__.py                包初始化
├── README.md                  目录说明
└── cli.py                     命令行入口
```

## 职责与依赖

- `scenarios/building_tasks/` 定义任务输入、初始条件、外部事件、参考流程和验收条件，
  并组装任务需要的 App 与 Runtime。
- `agents/common/` 提供各运行模式可复用的执行循环、消息管理和工具构造；
  共用配置与提示词位于 `agent_config.py`，应用专家封装位于 `app_agent.py`。
- `agents/execution_modes/` 保存各模式的构建与专用执行逻辑。Agent 通过 CPS
  提供的工具观察和操作建筑。
- `cps/apps/` 管理业务状态和操作规则，`cps/physics/` 推进物理状态并生成模拟观测，
  `cps/configs/rooms/` 提供房间、设备和传感器配置。CPS 不导入具体 Agent 或场景实现。
- `cps/adapters/` 提供传感器协议接入，`cps/simulators/` 提供独立模拟进程。
- `events/` 提供事件机制和运行编排。事件分类输出处理提示，
  具体房间路由与任务下发位于 `agents/execution_modes/multi_agent/native/`。
- `events/engine.py` 是统一运行编排入口，连接 Agent、场景、CPS 和验收接口；
  `shared/` 中的基础模块保持独立，不导入这些业务实现。
- `shared/workflow.py` 保存执行步骤；CLI 使用 `shared/artifacts.py` 汇总运行配置、
  状态、开销、验收结果和产物索引，并保存 JSON/JSONL 文件。
- 网页前端仍位于项目根目录的 `web/`；`visualization/` 是对应 Python 后端。

## 运行模式

通过 CLI 参数 `--building-agent-mode` 选择 `single`、`multi` 或 `jev`，默认使用 `single`。
当前多 Agent 模式使用 `multi_agent/native/` 中的原生实现。

| 模式 | 构建入口 | 执行方式 |
| --- | --- | --- |
| 单 Agent | `single_agent/agent_builder.py` 中的 `build_controller_agent()` | 一个控制器直接调用场景工具，统一处理建筑任务 |
| 多 Agent | `multi_agent/native/supervisor_agent.py` 中的 `build_building_multi_agent_system()` | 主管负责协调与委派，房间 Agent 使用限定范围的工具执行任务 |
| Jev | `jev/jev_agent.py` 中的 `JevAgent` | Jev 根据状态快照和候选菜单选择工具及参数，Hybrid 可调用 LLM 回退 |

各模式复用通用 Agent 执行循环、场景定义、CPS 和结果记录机制。
多 Agent 模式中的主管与房间 Agent 各自维护对话和运行记录，建筑业务状态由同一个
`BuildingWorldApp` 管理。新增模式时，可在 `agents/execution_modes/` 下组织专用代码，
并接入 CLI 的模式选择与构建分支。

建筑领域事件在 `events/types.py` 定义，CPS 应用层公开同一组事件类型。

### 从终端运行 Jev

安装 `requirements-building.txt` 中的依赖，并在当前终端设置 `TYPESAFE_API_KEY` 后运行 Pure Jev。

```powershell
python -m smartoffice.cli --agent --building-agent-mode jev --jev-mode pure --scenario scenario_building_kechuang_l1_hvac_control --output-dir runs/jev-pure
```

将 `--jev-mode pure` 改为 `--jev-mode hybrid` 可启用 LLM 回退。默认回退模型为 `deepseek-chat`，
使用该模型时需设置 `DEEPSEEK_API_KEY`。可用 `--provider`、`--model` 和 `--endpoint` 配置回退模型。
Hybrid 使用 `--jev-hybrid-mode full` 或 `--jev-hybrid-mode reflex` 选择策略，默认 `full`。
Full 先让 Jev 选工具和参数，整步置信度低于阈值时，由 LLM 重选工具并填参。
Reflex 根据工具置信度判断。低于阈值且工具有参数时，固定工具并交给 LLM 填参，失败时交还 Jev。
工具置信度达标时，Reflex 使用 Jev 填出的参数。动作重复无进展或结束校验多次拒绝时，
Reflex 也可在相应分支调用 LLM 重做整步。
Jev 填参时遇到空菜单，会把该工具移出本轮候选，再重新选工具。

TypeSafe 使用 `--jev-model` 和 `--jev-endpoint` 配置，默认模型为 `jev-latest`。
运行报告中的 `evaluation.validation.success` 表示场景是否通过验收，
`controller_telemetry` 记录 Jev 请求数以及 Reflex、Full 各自的回退次数。

### 使用线上开源模型调试 Jev

可用 [Decider Cloud 的 Kev-4B](https://decider.cloud/docs/) 临时代替 TypeSafe Jev。公开预览期间无需 API Key，首次请求可能需要等待模型加载。

```powershell
$env:FAIRY_LLM_REQUEST_TIMEOUT_S = '60'
python -m smartoffice.cli --agent --building-agent-mode jev --jev-mode pure --jev-endpoint https://api.decider.cloud --jev-model kev-4b --scenario scenario_building_kechuang_l1_hvac_control --output-dir runs/jev-online/kev-debug
```

切回 TypeSafe Jev 时，使用上面的 Pure Jev 启动命令。

也可以用 DeepSeek API 做主决策。先在当前终端设置 `DEEPSEEK_API_KEY`，然后运行下面的命令。

```powershell
python -m smartoffice.cli --agent --building-agent-mode jev --jev-mode pure --jev-provider deepseek --scenario scenario_building_kechuang_l1_hvac_control --output-dir runs/jev-online/deepseek-debug
```

此时默认模型为 `deepseek-flash`，可用 `--jev-model` 或 `--jev-endpoint` 覆盖模型和地址。
DeepSeek 以 JSON 返回选项和估计的置信度，便于测试工具及参数选择流程。Hybrid 的回退 API
仍由 `--provider`、`--model` 和 `--endpoint` 指定。
之后用 `--jev-provider typesafe` 启动即可切回 TypeSafe，默认模型为 `jev-latest`。

## 常用入口

```python
from smartoffice.agents.common.agent import Agent
from smartoffice.agents.execution_modes.single_agent import build_controller_agent
from smartoffice.agents.execution_modes.multi_agent.native import build_building_multi_agent_system
from smartoffice.cps.apps.building_world.runtime import BuildingWorldRuntime
from smartoffice.scenarios import Scenario, get_scenario_class, list_scenarios
from smartoffice.events import BuildingEventQueue
from smartoffice.events.engine import Engine
from smartoffice.shared.workflow import Workflow
```

命令行继续使用 `python -m smartoffice.cli`，可视化继续使用
`python -m smartoffice.visualization`。MQTT 模拟器入口为
`python -m smartoffice.cps.simulators.building`。

场景目录使用 `building_tasks/`，场景 ID 继续使用 `scenario_building_kechuang_...`，
便于与既有工具调用和运行产物对应。

默认运行产物位于项目根目录的 `runs/`，可通过 `--output-dir` 指定位置。
`<scenario_id>.run_report.json` 汇总单次运行结果，工作流与过程日志分别保存为独立文件；
批次汇总表由 `scripts/` 下的批量运行脚本生成。

运行主测试：

```powershell
python -m pytest tests -q
```

独立的 SPADE 原型使用自己的包目录和依赖环境，参见
[`experiments/spade_poc/README.md`](../experiments/spade_poc/README.md)。
