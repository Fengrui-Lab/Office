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
│       └── multi_agent/        多 Agent 模式
│           └── native/         原生主管与房间 Agent 协作实现
│               ├── supervisor_agent.py 主管协调、任务委派、事件路由与系统组装
│               ├── room_agents.py 房间 Agent、工具范围限制与会话管理
│               ├── room_contracts.py 房间委派契约的类型导出
│               └── room_resolution.py 房间任务结果与事件的确定性判断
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

通过 CLI 参数 `--building-agent-mode single` 或 `--building-agent-mode multi`
选择运行模式，默认使用 `single`。
当前多 Agent 模式使用 `multi_agent/native/` 中的原生实现。

| 模式 | 构建入口 | 执行方式 |
| --- | --- | --- |
| 单 Agent | `single_agent/agent_builder.py` 中的 `build_controller_agent()` | 一个控制器直接调用场景工具，统一处理建筑任务 |
| 多 Agent | `multi_agent/native/supervisor_agent.py` 中的 `build_building_multi_agent_system()` | 主管负责协调与委派，房间 Agent 使用限定范围的工具执行任务 |

两种模式复用通用 Agent 执行循环、模型客户端、场景定义、CPS 和结果记录机制。
多 Agent 模式中的主管与房间 Agent 各自维护对话和运行记录，建筑业务状态由同一个
`BuildingWorldApp` 管理。新增模式时，可在 `agents/execution_modes/` 下组织专用代码，
并接入 CLI 的模式选择与构建分支。

建筑领域事件在 `events/types.py` 定义，CPS 应用层公开同一组事件类型。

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
