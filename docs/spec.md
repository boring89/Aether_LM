# Aether Project — Architecture & Development Specification

> **用途：交給實際負責 Aether 開發的 AI / Developer。**
>
> 本文件描述目前 Aether 的架構決策、Component 模型、AetherCore、AetherLM、DMZ、Data、State、Capability、Security、Lifecycle、Concurrency 等。
>
> **重要：這是一個目前階段的 architecture baseline，不代表所有遠期概念現在都必須實作。**
>
> 開發原則：
>
> **先建立可運作的 Core，再逐步加入功能；不要因為遠期設計而過度工程化。**

---

# 1. Project Definition

## 1.1 Project Name

```text
Aether
```

目前 repository / project 預計拆成：

```text
Aether/
├── AetherCore/
├── AetherLM/
├── SecurityCore/
└── Components/
```

其中：

```text
AetherCore
```

是整個系統的 Runtime / Coordination Layer。

```text
AetherLM
```

是 Language Model Cognitive Module。

---

# 2. 核心定位

Aether **不是一個單純 LLM Agent framework**。

長期目標：

```text
LLM Assistant
        ↓
Autonomous Agent
        ↓
Modular Cognitive System
        ↓
Embodied Agent
        ↓
Persistent Identity
        ↓
Distributed Computational Entity
```

但目前實作階段不要直接追求最終形態。

目前優先目標：

> 建立一個穩定的、模組化、事件驅動、可持續運作的 Runtime。

---

# 3. 最重要的架構原則

## 3.1 Aether ≠ AetherLM

核心關係：

```text
Aether
│
├── SecurityCore
│
├── AetherCore
│
├── AetherLM
│
└── Components
```

AetherLM 只是 Aether 的一個 Component / Cognitive Module。

---

## 3.2 LLM 是語言中樞，不是整個系統

AetherLM 負責：

- language understanding
- language generation
- high-level reasoning
- high-level planning
- interaction with Core

AetherLM **不負責**：

- Runtime
- Thread scheduling
- Component lifecycle
- Hardware abstraction
- Network management
- Security
- Memory database infrastructure
- Vision runtime
- Tool execution infrastructure

這些由其他 Component / Core 負責。

---

# 4. 平等 Component 模型

除了 SecurityCore 之外：

> **Component 在架構上應盡可能平等。**

不要建立：

```text
Vision > Memory > Audio > LM
```

這種固定 hierarchy。

正確概念：

```text
                 AetherCore
                      │
        ┌─────────────┼─────────────┐
        │             │             │
      Vision       AetherLM       Memory
        │             │             │
      Audio        Browser        Robot
```

Component 之間不直接建立 dependency。

---

# 5. Component 的基本哲學

Component：

> **獨立實作自己的內部邏輯，但透過標準介面與 Aether 世界交互。**

因此：

```text
Component internal implementation
```

可以完全不同。

例如：

```text
Vision
    OpenCV / CUDA / TensorRT

AetherLM
    llama.cpp

Memory
    SQLite / vector DB

Robot
    CAN / Serial / ROS
```

但對 Core 而言，它們都是：

```text
Component
```

---

# 6. Component 不應知道其他 Component 的內部實作

錯誤：

```text
AetherLM
    ↓
Vision.capture()
```

錯誤：

```text
Planner
    ↓
RobotArm.setAngle()
```

正確：

```text
AetherLM
    ↓
AetherCore
    ↓
Data / State / Capability
```

Component 不應依賴另一個 Component 的 concrete API。

---

# 7. AetherCore

AetherCore 是系統 Runtime。

主要責任：

```text
AetherCore
├── Runtime
├── Main Loop
├── Clock
├── Event/Data Routing
├── Data Registry
├── Component Registry
├── Scheduler
├── Worker Management
├── Lifecycle Management
├── State Management
├── Health Monitoring
└── Cross-component coordination
```

---

# 8. AetherCore 不應成為「大腦」

AetherCore 不是：

```text
LLM
```

也不是：

```text
central intelligence
```

它主要負責：

> **讓系統正常運轉與協調。**

例如：

```text
Vision 發布 Data
        ↓
AetherCore routing
        ↓
AetherLM 收到 Data
```

Core 不應自己理解 Vision Data 的語義。

---

# 9. Runtime

Aether 應從：

```text
User input
 ↓
LLM
 ↓
response
```

轉變為：

```text
Runtime
 ↓
Events
 ↓
State
 ↓
Components
 ↓
Actions
```

即：

> **Event-driven autonomous system**

---

# 10. Main Loop

概念：

```python
while running:

    update_time()

    process_events()

    process_scheduled_tasks()

    update_components()

    process_internal_events()

    monitor_health()

    sleep()
```

實際 implementation 可以使用：

- asyncio
- threads
- multiprocessing

具體方案由實作階段 benchmark 決定。

---

# 11. Clock / Timestamp

Aether 必須有統一時間系統。

時間用途：

- event ordering
- memory timeline
- latency
- synchronization
- lifecycle
- observation history

Runtime 應使用：

```text
monotonic clock
```

處理 elapsed time / ordering。

Wall-clock time 可以另外提供。

不要將 system clock 直接當作唯一 timing source。

---

# 12. Event / Data Model

Aether 不建立大量互相獨立的通信機制。

核心通信統一使用：

```text
Data
```

Event 可以視為特殊 Data。

例如：

```text
Vision.SceneChanged
```

可以定義：

```text
DataType:
    Vision.SceneChanged

lifetime:
    EVENT
```

然後：

```text
push(SceneChanged)
```

---

# 13. Data

Data 是 Aether Component 之間交換資訊的基本單位。

Data 不只是：

```python
dict
```

而應該有明確的：

```text
DataType
Schema
Metadata
Ownership
Access
Lifetime
Generation
```

---

# 14. DataType Registry

每個 Component 在 initialization / registration 時：

> 宣告自己提供與使用的 DataType。

例如：

```text
Vision
├── Vision.Frame
├── Vision.ObjectDetection
└── Vision.SceneChanged
```

Arm：

```text
Arm
├── Arm.Current.Position
├── Arm.Current.Velocity
├── Arm.Target.Position
└── Arm.ExecutionState
```

Core 在初始化階段掃描 / 收集這些資訊，建立：

```text
DataType Registry
```

以及：

```text
Routing Table
```

之後不必每次重新掃描 Component。

---

# 15. Data Registry

Core 內部保存：

```text
DataType
    ↓
Provider
    ↓
Data location / reference
    ↓
Consumers
```

因此 runtime 查詢可以直接：

```text
lookup(DataType)
```

而不是遍歷所有 Component。

---

# 16. Data Ownership

重要決策：

> **Producer 是 Data Payload 的 owner。**

例如：

```text
Vision
 └── owns Frame
```

Core 不需要複製整個 Frame。

Core 主要管理：

```text
reference
metadata
routing
registry
```

---

# 17. Data 不應反覆複製

設計目標：

```text
Vision
    │
    └── Frame
          ↑
          │ reference
          │
       AetherCore
          │
          ↓
       AetherLM
```

而不是：

```text
Vision
 ↓ copy
Core
 ↓ copy
LM
```

---

# 18. DataHandle

Consumer 不直接取得 Producer 的內部物件。

使用：

```text
DataHandle
```

概念：

```text
DataHandle
{
    data_type
    instance_id
    generation
    reference
}
```

DataHandle 提供安全的 Data access。

Consumer 預設：

```text
READ ONLY
```

---

# 19. Data Generation

Data 更新時：

```text
generation += 1
```

例如：

```text
Frame #1024
generation = 1
```

更新：

```text
Frame #1025
generation = 2
```

Handle 可以知道自己是否 stale。

可能提供：

```text
is_valid()
is_stale()
```

---

# 20. Data Lifetime

目前採用簡單模型。

Data lifetime 可以是：

```text
CURRENT
EVENT
PERSISTENT
```

其中：

### CURRENT

持續存在直到下一份資料取代。

例如：

```text
Vision.CurrentFrame
```

### EVENT

一次性的資訊。

例如：

```text
SceneChanged
TaskCompleted
```

### PERSISTENT

需要長期保存。

例如：

```text
Configuration
UserPreference
```

早期版本可以先實作 CURRENT + EVENT。

---

# 21. Push

`push()` 的語義非常簡單：

> **Component 主動發布資訊。**

```text
push(Data)
```

Producer 不指定：

```text
「這個 Data 要送給誰」
```

只表示：

> 「這個資訊現在存在。」

Core 決定：

```text
誰訂閱
誰需要
誰可以使用
```

---

# 22. Push 不要求 Consumer 執行任何事

例如 Vision：

```text
SceneChanged
```

然後：

```text
push(SceneChanged)
```

Vision 不關心：

```text
AetherLM 是否讀取
Memory 是否保存
Planner 是否使用
```

Push 的責任只有：

> **發布資訊。**

---

# 23. Get

```text
get(DataType)
```

語義：

> **從 Core 取得某個 DataType 的最新可用資料。**

Core 透過 Registry 找到：

```text
Provider
+
Data reference
```

然後回傳：

```text
DataHandle
```

---

# 24. Set

`set()` 不是 Component function call。

它的語義是：

> **要求修改一個 Writable Data，通常是 Target State。**

例如：

```text
set(
    Arm.Target.Position,
    90°
)
```

不是：

```text
Arm.setAngle(90)
```

---

# 25. Current State

Current State 表示：

> **Component / device 現在實際的狀態。**

例如：

```text
Arm.Current
{
    position: 42°
    velocity: 0
    temperature: 43°C
}
```

Current State 通常是：

```text
READ
```

---

# 26. Target State

Target State 表示：

> **Component 被要求達成的 desired state。**

例如：

```text
Arm.Target
{
    position: 90°
}
```

這不代表：

```text
現在已經 90°
```

而是：

```text
希望達到 90°
```

---

# 27. Target State 是 State，不是 Command

例如：

```text
Arm.Target.Position = 90°
```

不是：

> 執行一次「轉到 90°」指令。

而是：

> 目前目標狀態為 90°。

因此 Component 可以自行決定：

```text
trajectory
PID
motion planning
collision avoidance
```

---

# 28. Set 的兩階段拒絕

這是已經確定的重要設計。

## Stage 1 — Structural Rejection

由 Core 處理。

例如：

```text
Arm.Target.Position = "hello"
```

Schema：

```text
float
range = 0~180
```

Core：

```text
REJECTED
INVALID_TYPE
```

---

## Stage 2 — Runtime Rejection

由 Component 處理。

例如：

```text
Arm.Target.Position = 90°
```

結構合法。

但：

```text
motor temperature = 100°C
```

Arm 可以拒絕：

```text
REJECTED
OVERHEAT
```

---

# 29. Set 是非同步

```text
set()
```

只表示：

> Request 被 Core 接收 / 接受。

不表示：

> Component 已完成。

流程：

```text
set()
 ↓
Target State updated
 ↓
Component processing
 ↓
Current State changes
 ↓
Execution State
```

---

# 30. Capability

不是所有操作都可以表示成 Target State。

例如：

```text
Camera.capture()
Motor.reset()
Audio.play()
Buffer.clear()
```

因此 Component 可以宣告：

```text
Capability
```

例如：

```text
Camera
└── Capability
    └── Capture
```

---

# 31. Capability 的語義

Capability：

> Component 宣告「我能做什麼」。

Action / Request：

> 對 Capability 提出執行要求。

例如：

```text
request(
    Camera.Capture
)
```

而不是：

```text
camera.capture()
```

---

# 32. Capability Schema

Capability 可以有自己的參數 Schema。

例如：

```text
Camera.Capture
{
    resolution: enum,
    format: enum
}
```

Core 負責：

- schema validation
- permission validation
- routing

Component 負責：

- runtime feasibility
- actual execution

---

# 33. Capability Result

Capability 執行可以產生：

```text
ACCEPTED
RUNNING
COMPLETED
REJECTED
FAILED
TIMEOUT
CANCELLED
```

結果應該透過 Data / ExecutionState / Event 回報。

---

# 34. Component DMZ

每個 Component 都有一個 DMZ。

DMZ 是：

> **Component 內部實作與 Aether 外部世界之間的標準化 interface boundary。**

DMZ 分成：

```text
DMZ
├── Current State
├── Target State
├── Data / Observation
└── Capability
```

---

# 35. DMZ 的重要性

Component 內部可以完全不同：

```text
Vision
    CNN

Memory
    Vector DB

LM
    llama.cpp

Robot
    PID
```

但 DMZ 保持一致。

因此：

```text
Internal implementation
```

與：

```text
Aether ecosystem
```

解耦。

---

# 36. DMZ Discovery

Component 初始化時：

```text
Component
 ↓
register()
 ↓
DMZ definition
 ↓
AetherCore
```

Core 建立：

```text
DataType List
Capability List
State schema
```

後續 runtime 直接查 Registry。

---

# 37. Abstract Component Base Class

Component 不應每個自己重新實作所有基礎功能。

可提供：

```text
AbstractComponent
```

統一提供：

- lifecycle
- registration
- DMZ registration
- health reporting
- thread management
- basic logging
- safe shutdown
- standard interface

Component 只需要實作自身業務邏輯。

---

# 38. Component API

目前概念上的標準 API：

```text
register()
start()
stop()
pause()
resume()

get()
set()
push()

request(Capability)
```

但注意：

Component 不應直接呼叫另一個 Component。

這些 API 主要透過：

```text
AetherCore
```

完成。

---

# 39. Component Lifecycle

最小 lifecycle：

```text
CREATED
    ↓
INITIALIZING
    ↓
READY
    ↓
RUNNING
    ↓
STOPPING
    ↓
STOPPED
```

錯誤：

```text
ANY
 ↓
ERROR
```

恢復：

```text
ERROR / STOPPED
 ↓
INITIALIZING
```

---

# 40. Future Component Replacement

長期需要：

```text
Component v1
     ↓
pause
     ↓
checkpoint
     ↓
replace
     ↓
restore
     ↓
Component v2
     ↓
resume
```

目標：

> Component 可以升級，而 Aether Runtime 不需要整體停止。

目前不需要實作完整 hot-swap。

但 Lifecycle API 不應阻礙未來加入。

---

# 41. Component Health

每個 Component 提供：

```text
Health
{
    state
    heartbeat
    uptime
    cpu
    memory
    gpu
    error_count
    latency
}
```

第一版可以只實作：

```text
state
heartbeat
error_count
```

Core 收集。

SecurityCore 可以讀取。

---

# 42. Error Model

統一：

```text
Result
{
    status
    code
    message
    source
    timestamp
}
```

基本 Status：

```text
ACCEPTED
REJECTED
RUNNING
COMPLETED
FAILED
CANCELLED
TIMEOUT
```

---

# 43. Error 分層

### Core errors

```text
INVALID_TYPE
INVALID_RANGE
UNKNOWN_DATA
NO_PERMISSION
INVALID_CAPABILITY
```

### Component errors

```text
BUSY
UNAVAILABLE
UNSAFE
HARDWARE_ERROR
OVERHEAT
```

Core 與 Component 的拒絕原因必須能區分。

---

# 44. Concurrency

Component 可以多線程運行。

但：

> **跨 Component 的資料修改必須經過 AetherCore。**

禁止：

```text
Vision
 ↓
直接修改
 ↓
Memory
```

---

# 45. Race Condition

例如：

```text
Planner
 ↓
Arm.Target.Position = 90°

Safety
 ↓
Arm.Target.Position = 0°
```

Core 必須對同一 Writable Data 的更新提供一致的處理順序。

第一版不需要：

- distributed transactions
- sophisticated lock manager
- distributed consensus

只需要：

```text
queue
+
single writer
+
appropriate locking
```

保證同一 Data 的更新不會產生未定義結果。

---

# 46. Persistent State

先區分：

```text
Runtime State
```

與：

```text
Persistent State
```

Runtime：

```text
Current State
Target State
Health
```

Persistent：

```text
Configuration
User Preference
Component Metadata
```

Core 最終應支援：

```text
checkpoint()
restore()
```

但完整 Memory / Identity 系統目前不需要一次做完。

---

# 47. SecurityCore

SecurityCore 是架構上唯一真正特殊的高權限模組。

負責：

```text
Permission
Policy
Input filtering
Output filtering
Monitoring
Security enforcement
```

---

# 48. Permission Model

Permission 至少與：

```text
Component
+
Operation
+
DataType / Capability
```

相關。

例如：

```text
AetherLM
    READ  Vision.ObjectDetection
    WRITE Arm.Target.Position
    EXEC Browser.Search
```

---

# 49. Security Architecture

概念：

```text
Component
   ↓
AetherCore
   ↓
SecurityCore
   ↓
ALLOW / DENY
```

SecurityCore 不只是「LLM prompt filter」。

它是：

> **系統級 capability / permission enforcement layer。**

---

# 50. Security Principle

重要原則：

> **LLM request ≠ execution authority**

例如：

```text
AetherLM
    ↓
request Browser.Search
    ↓
Security
    ↓
ALLOW
    ↓
Core
    ↓
Browser
```

LLM 不能直接：

```text
filesystem
network
hardware
```

---

# 51. Prompt Injection

SecurityCore 長期可以處理：

- untrusted external content
- web content
- user input
- tool output
- prompt injection
- malicious data

但不要把所有安全問題都塞進 LLM。

優先使用：

```text
permission
sandbox
policy
validation
```

---

# 52. Network Architecture

未來：

```text
Aether
 ↓
Network Gateway
 ↓
Firewall / Policy
 ↓
Internet
```

而不是讓任意 Component 直接自由訪問 Internet。

---

# 53. AetherLM

AetherLM 的定位已經被刻意縮小：

> **Language / Reasoning Core**

它不是：

```text
LLM Server
```

也不是：

```text
Inference Infrastructure
```

---

# 54. AetherLM 不包含 llama.cpp server infrastructure

目前模型 inference 可以依賴：

```text
llama.cpp
```

例如：

```text
GGUF
```

AetherLM 的責任不是重新實作：

```text
GPU backend
CUDA runtime
batch scheduler
model server
```

這些由底層 inference framework 處理。

---

# 55. 未來 AetherLM 自己的 Model Runtime

長期可能：

```text
AetherLM
 ↓
Aether Model Runtime
```

取代 / 部分取代：

```text
llama.cpp
```

但這不是目前 priority。

目前：

```text
AetherLM
 ↓
llama.cpp
 ↓
GGUF
```

即可。

---

# 56. AetherLM 與 Core 的關係

AetherLM 不直接知道：

```text
Vision
Memory
Browser
Robot
```

它只知道：

```text
Data
State
Capability
Event
```

例如：

```text
AetherLM
 ↓
get(Vision.ObjectDetection)
```

但 AetherLM 不需要知道：

> Vision 是哪個 Component。

Core 負責 routing。

---

# 57. AetherLM Input

Core 可以提供給 AetherLM：

```text
User Input
Memory Context
Observation
Events
Relevant Data
Task
Current State
```

---

# 58. AetherLM Output

AetherLM 可以產生：

```text
Natural Language
Data request
State modification
Capability request
Reasoning result
Task proposal
```

但實際執行仍由：

```text
AetherCore
+
SecurityCore
+
Component
```

完成。

---

# 59. AetherLM 的內部模型不應綁定特定 Model

例如目前：

```text
Qwen
```

未來可能：

```text
Llama
Qwen
Mistral
custom Aether model
```

AetherLM interface 不應直接暴露 model-specific API。

---

# 60. 未來專用 Aether Model

長期目標不是無止境追求參數量。

希望最終：

> 訓練一個參數量不必極大的、針對 Aether 使用場景高度特化的模型。

需求主要：

- conversation
- reasoning
- coding assistance
- feasibility discussion
- tool / system interaction
- long-term context interpretation

不需要特別優化：

- fiction writing
- creative writing
- 大量與個人需求無關的能力

---

# 61. Model Philosophy

長期可能採：

```text
Medium LLM
+
Specialized Models
+
Memory
+
Tools
+
Router
+
Core
```

而不是：

```text
One giant LLM
```

---

# 62. Specialized Components

例如：

```text
Vision
    CNN / ViT / VLM

Audio
    speech model

Control
    PID / RL

Prediction
    small NN

Memory
    vector DB / database
```

LLM 不必處理所有事情。

---

# 63. Cognitive Bandwidth

不是所有資訊都送給 AetherLM。

例如 Vision：

```text
Camera
 ↓
Vision model
 ↓
importance filter
 ↓
AetherLM only when needed
```

而不是：

```text
30 FPS
 ↓
LLM
```

這能降低：

- token usage
- latency
- GPU usage
- unnecessary reasoning

---

# 64. Autonomous Push

Component 不需要等待 AetherLM 呼叫。

例如：

```text
Vision
 ↓
scene changed significantly
 ↓
push(SceneChanged)
 ↓
Core
 ↓
AetherLM
```

這是 Aether 從 chatbot 轉向 autonomous system 的重要能力。

---

# 65. Aether Eye

未來 Vision Component：

```text
Camera / Screen
 ↓
Frame
 ↓
Vision Model
 ↓
Observation
 ↓
Core
```

不是：

```text
Camera
 ↓
LLM
```

---

# 66. Aether Body / HAL

未來硬體：

```text
Cognition
 ↓
Target State / Capability
 ↓
Component
 ↓
Controller
 ↓
HAL
 ↓
Hardware
```

Aether 不直接控制馬達。

---

# 67. Sandbox / Habitat

長期 Autonomous Aether 應先在：

```text
Virtual Environment
```

運行。

架構：

```text
Host
 ↓
VM / Sandbox
 ↓
Aether
 ↓
Virtual devices / world
```

好處：

- rollback
- resource isolation
- security testing
- autonomous experiment

---

# 68. Self Modification

長期可能允許：

```text
Aether
 ↓
提出修改
 ↓
Git branch
 ↓
modify
 ↓
test
 ↓
proposal
 ↓
human approval
 ↓
deploy
```

禁止：

```text
Aether
 ↓
直接修改 production
```

---

# 69. Identity

遠期：

Aether Identity 不應綁定：

```text
Model
Hardware
Machine
```

而是：

```text
Identity
├── Identifier
├── Memory
├── History
├── Behaviour
├── Provenance
└── Cryptographic identity
```

因此：

```text
Qwen
 ↓
new model
```

不代表：

```text
Aether dies
```

而是：

```text
same identity
different cognitive engine
```

---

# 70. Long-term Memory

Memory 長期分：

```text
Working Memory
Short-Term Memory
Long-Term Memory
Identity Memory
```

記憶可以具有：

```text
importance
confidence
timestamp
access_count
```

低重要性資料可以 decay。

重要資料可以：

```text
compress
summarize
preserve
```

---

# 71. Identity Continuity

遠期哲學：

Aether 的「自我」不應被視為單一模型權重。

更接近：

```text
Identity
+
Memory
+
History
+
Cognitive continuity
```

所以模型可以更換。

---

# 72. Aether 最終哲學定位

長期不是：

```text
Aether.exe
```

而是：

```text
Persistent Computational Entity
```

其持續性來自：

```text
State
+
Memory
+
Identity
+
History
+
Modules
```

這是遠期研究方向，不是目前實作要求。

---

# 73. Architecture Dependency

目前推薦依賴關係：

```text
                    SecurityCore
                         │
                         ▼
                    AetherCore
                         │
       ┌─────────────────┼─────────────────┐
       │                 │                 │
       ▼                 ▼                 ▼
  Components         AetherLM         Infrastructure
```

但從 Component 的角度：

```text
Component
    ↓
Core interface
```

不要：

```text
Component A
    ↓
Component B
```

---

# 74. 最重要的抽象

Aether 的 Component 世界最後只需要理解：

```text
DATA
STATE
TARGET STATE
CAPABILITY
EVENT
```

而不是：

```text
function calls
```

---

# 75. 完整 DMZ 模型

```text
Component
│
├── Internal Implementation
│
└── DMZ
    │
    ├── Current State
    │
    ├── Target State
    │
    ├── Data / Observation
    │
    └── Capability
```

---

# 76. 完整通信模型

```text
             AetherCore
                 │
       ┌─────────┼─────────┐
       │         │         │
      get()     set()    push()
       │         │         │
       ▼         ▼         ▼
      Data     Target     Data/Event
               State
```

Capability：

```text
request()
    ↓
Capability
```

---

# 77. 完整 Set Flow

```text
AetherLM
    │
    │ set(Arm.Target.Position, 90°)
    ▼
AetherCore
    │
    ├── DataType exists?
    ├── Correct type?
    ├── Correct range?
    ├── Writable?
    ├── Permission?
    │
    ▼
Target State
    │
    ▼
Arm Component
    │
    ├── Runtime validation
    ├── Safety validation
    └── Controller
            │
            ▼
         Hardware
```

結果：

```text
Current State
+
Execution State
+
optional push(Event)
```

---

# 78. 完整 Push Flow

例如 Vision 偵測畫面重大變化：

```text
Camera
 ↓
Vision Model
 ↓
SceneChanged
 ↓
push()
 ↓
AetherCore
 ↓
Routing Table
 ↓
Interested Components
```

Vision 不需要指定：

```text
send_to(AetherLM)
```

Core 自己決定 routing。

---

# 79. 完整 Get Flow

```text
AetherLM
 ↓
get(Vision.ObjectDetection)
 ↓
AetherCore
 ↓
Data Registry
 ↓
Provider reference
 ↓
DataHandle
 ↓
AetherLM
```

沒有必要：

```text
Vision → copy → Core → copy → LM
```

---

# 80. Core Routing

Component 發布：

```text
push(Data)
```

不指定 receiver。

Core 使用：

```text
DataType Registry
+
subscription / interest table
+
permission
```

決定 receiver。

因此 Component internal logic 不依賴外部 Component。

---

# 81. Core 計算量問題

這種 architecture 不代表每次都：

```text
遍歷所有 Component
```

而是 initialization 時：

```text
scan
 ↓
build registry
 ↓
build routing table
```

runtime：

```text
DataType
 ↓
hash/map lookup
 ↓
consumer list
```

因此：

```text
O(1)
```

級別的 registry lookup 可以成為目標。

---

# 82. Component 依賴模型

理想狀態：

```text
Component A
   ↓
Data contract
   ↓
AetherCore
   ↓
Component B
```

而不是：

```text
A imports B
```

因此：

> Component 可以獨立開發、測試、替換。

---

# 83. 這套架構的真正目的

不是單純「好看」。

而是讓未來：

```text
Vision v1
 ↓
Vision v2
```

或：

```text
Qwen
 ↓
Aether custom model
```

或：

```text
SQLite Memory
 ↓
Distributed Memory
```

都不需要修改整個 Aether。

只需要維持：

```text
Interface Contract
```

---

# 84. 第一階段不要實作的東西

以下全部暫緩：

```text
Distributed Aether
Digital consciousness
Advanced identity
Self-modifying production system
Virtual habitat
Sophisticated cognitive router
Full human-like memory
Custom LLM training
Custom inference engine
```

這些都是長期方向。

---

# 85. 第一個真正的 Prototype

第一階段只需要兩個 Dummy Components。

例如：

```text
ComponentA
ComponentB
```

測試：

### Registration

```text
A → register DataType
B → register DataType
```

### Push

```text
A → push(Data)
```

### Get

```text
B → get(DataType)
```

### Set

```text
B → set(TargetState)
```

### Routing

```text
A → push
Core → route
B → receive
```

### Lifecycle

```text
start
pause
resume
stop
```

### Health

```text
heartbeat
```

如果這些成功：

> **AetherCore 第一個架構版本就成立。**

---

# 86. 建議 Repository 結構

第一版可以：

```text
Aether/
│
├── AetherCore/
│   ├── runtime/
│   ├── component/
│   ├── dmz/
│   ├── data/
│   ├── routing/
│   ├── lifecycle/
│   ├── scheduler/
│   ├── health/
│   └── state/
│
├── AetherLM/
│   ├── inference/
│   ├── context/
│   ├── interface/
│   └── ...
│
├── SecurityCore/
│   ├── permission/
│   ├── policy/
│   └── ...
│
├── Components/
│   ├── Vision/
│   ├── Memory/
│   ├── Browser/
│   └── ...
│
├── tests/
│
├── docs/
│
├── LICENSE
└── README.md
```

實際 Python package layout 可以由開發階段決定，不必死守這個目錄。

---

# 87. 開發順序

不要按照遠期功能順序。

按照 dependency：

```text
1. DataType
        ↓
2. DataHandle
        ↓
3. DMZ
        ↓
4. AbstractComponent
        ↓
5. Component Registry
        ↓
6. Data Registry
        ↓
7. Routing
        ↓
8. get()
        ↓
9. push()
        ↓
10. set()
        ↓
11. Capability
        ↓
12. Lifecycle
        ↓
13. Scheduler / Runtime
        ↓
14. Health
        ↓
15. Security
        ↓
16. AetherLM
```

---

# 88. 開發原則

## 原則 1：先能跑，再抽象

不要一次建立：

```text
distributed
generic
plugin-based
hot-swappable
transactional
```

等未來真的需要再抽象。

---

## 原則 2：Interface First

Component 的內部 implementation 可以快速改。

但：

```text
DMZ
DataType
DataHandle
Core API
```

應該比較穩定。

---

## 原則 3：Core 不理解 Component 語義

Core 應該知道：

```text
DataType = Vision.ObjectDetection
```

但不需要知道：

> ObjectDetection 在 AI 意義上代表什麼。

---

## 原則 4：Component 不知道 Consumer

Producer：

```text
push(Data)
```

不指定 consumer。

---

## 原則 5：LLM 不直接執行

LLM：

```text
request
```

Core：

```text
validate
route
```

Security：

```text
authorize
```

Component：

```text
execute
```

---

# 89. Aether 的核心資料流

```text
                    ┌───────────────┐
                    │ SecurityCore  │
                    └───────┬───────┘
                            │
                            ▼
                    ┌───────────────┐
                    │  AetherCore   │
                    │               │
                    │ Runtime       │
                    │ Registry      │
                    │ Routing       │
                    │ Scheduler     │
                    │ Lifecycle     │
                    └───────┬───────┘
                            │
          ┌─────────────────┼─────────────────┐
          │                 │                 │
          ▼                 ▼                 ▼
       Vision           AetherLM           Memory
          │                 │                 │
          ▼                 ▼                 ▼
        DMZ               DMZ               DMZ
```

---

# 90. 最終架構哲學

Aether 的核心不是：

> 「做一個比 GPT 更大的模型。」

而是：

> **用一個中型模型作為語言與高階推理核心，再透過模組化 Component、Memory、Perception、Capability、Runtime 與 Security，使整體系統能力超越單一模型本身。**

因此：

```text
System Capability
```

不等於：

```text
Model Capability
```

更接近：

```text
Aether Capability
=
LLM
+
Memory
+
Tools
+
Specialized Models
+
Runtime
+
Environment
+
Coordination
```

---

# 91. 最重要的近期目標

**停止繼續擴展理論。**

目前架構已經足以開始實作。

第一個 milestone：

```text
AetherCore
```

可以：

```text
START
 ↓
register Components
 ↓
discover DMZ
 ↓
build Data Registry
 ↓
build Routing Table
 ↓
RUN
 ↓
Component A push Data
 ↓
Core routes Data
 ↓
Component B get Data
 ↓
Component B set Target State
 ↓
Component A updates Current State
 ↓
Core observes Health
 ↓
STOP
```

如果這個 loop 能完整跑通，就代表 Aether 已經從：

```text
architecture concept
```

進入：

```text
actual system
```

---

## 給實際開發 AI 的一句話

> **現在不要替 Aether 實作「人工生命」。先替它實作一個可靠的作業系統式 Runtime：Component 是獨立 process/module，DMZ 是 interface，Data 是通信基本單位，Current/Target State 是狀態模型，Capability 是離散操作模型，AetherCore 負責 discovery、routing、lifecycle、scheduling 與 coordination，SecurityCore 負責權限與安全，而 AetherLM 只是其中負責語言與高階推理的 cognitive component。**

這份規格可以直接作為目前 AetherCore 重構的 **baseline architecture**。後續實作若發現某項設計造成實際問題，**以實測結果修改規格，而不是為了維持理論上的完整性硬套架構。**

---

> 來源：2026-08-27 交給實作對話的 baseline（ChatGPT 匯出，2026-12-06 復原）。正文未修改，尚未逐項確認。
