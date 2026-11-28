# Smartoffice 代码结构

代码按 Agent 决策、场景实验和建筑环境三类职责组织。跨模块基础文件集中放在
`shared/`；`agents/common/` 和 `scenarios/common/` 分别保存各自模块内部的公共机制。

```text
smartoffice/
├── agents/
│   ├── common/                 通用 Agent、消息历史和工具调用循环
│   ├── llm/                    模型客户端
│   ├── controllers/            Agent 配置、构建与 App 专家代理
│   └── building/               建筑监督者、房间 Agent、路由与任务执行检查
├── scenarios/
│   ├── common/                 场景基类、注册和动态事件
│   ├── building_kechuang/      科创楼任务；保留 k1315/k1316/k1324/l1/l3
│   ├── evaluation/             验收结果、Oracle 匹配和工作流比较
│   ├── engine.py               场景初始化、运行、回放与评估
│   └── artifacts.py            运行报告、日志和指标输出
├── environment/
│   ├── apps/                   业务工具、建筑状态、传感器聚合与 Runtime
│   ├── physics/                物理计算、设备效果和模拟观测
│   ├── configs/rooms/          房间、设备和传感器静态配置
│   ├── events/                 建筑事件类型、定时队列和确定性事件分类
│   ├── adapters/               协议接入、点位映射和读数转换
│   └── simulators/             独立 MQTT 传感器模拟程序
├── visualization/             可视化后端、场景保存和实验状态推送
├── shared/                    跨模块共享基础代码
│   ├── workflow.py            通用执行记录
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

- 场景组织 Agent 和环境，定义任务输入、外部事件、参考流程和验收条件。
- Agent 通过环境工具观察和操作建筑；通用执行记录使用 `shared/workflow.py`。
- `shared/` 保存跨模块共享的基础机制，不导入 Agent、场景、环境或可视化实现。
- 环境保存业务状态、执行规则和物理仿真，不导入具体 Agent 或场景实现。
- 环境事件分类只输出是否需要处理的提示；具体房间路由与任务下发位于
  `agents/building/`。这使独立仿真和 Oracle 回放也能使用一致的事件边界。
- 网页前端仍位于项目根目录的 `web/`；`visualization/` 是对应 Python 后端。

## 原 controllers 的拆分

| 原模块 | 当前位置 |
| --- | --- |
| `agent_builder.py`、`agent_config.py`、`app_agent.py` | `agents/controllers/` |
| `building/multi_agent.py`、`room_agents.py`、`room_contracts.py`、`room_resolution.py` | `agents/building/` |
| `building/fair_eval.py`（执行前检查） | `agents/building/fair_eval.py` |
| `engine.py` | `scenarios/engine.py` |
| `run_artifacts.py` | `scenarios/artifacts.py` |
| `event.py`（场景动态事件） | `scenarios/common/events.py` |
| `building/event_queue.py`、`building/trigger_policy.py` | `environment/events/` |

建筑领域事件在 `environment/events/types.py` 定义；应用层继续公开同一组事件类型，
避免出现两套不一致的事件对象。

## 常用入口

```python
from smartoffice.agents.common.agent import Agent
from smartoffice.agents.controllers import build_controller_agent
from smartoffice.agents.building import build_building_multi_agent_system
from smartoffice.scenarios import Scenario, get_scenario_class, list_scenarios
from smartoffice.scenarios.engine import Engine
from smartoffice.environment.events import BuildingEventQueue
from smartoffice.shared.workflow import Workflow
```

命令行继续使用 `python -m smartoffice.cli`，可视化继续使用
`python -m smartoffice.visualization`。MQTT 模拟器入口为
`python -m smartoffice.environment.simulators.building`。场景 ID、工具名和历史运行产物保持原值。

运行主测试：

```powershell
python -m pytest tests -q
```

独立的 SPADE 原型使用自己的包目录和依赖环境，参见
[`experiments/spade_poc/README.md`](../experiments/spade_poc/README.md)。
