# 在本地使用 ECC 自动调参

[English](local-tuning.md) · [MCP 工具清单](mcp-tools.md)

独立版 `ecos-agent` 通过本地 MCP 调用 ECC CLI。宿主模型可以负责提出目标、调用工具和解释证据。确定性规划器能独立完成候选的选择、复跑和比较。Studio、Web 以及外部委托的会话仍由各自的服务管理。

## 从已登记的工作区开始

```bash
ecos-agent mcp --mode local --project /path/to/project --policy candidate
```

启动本地 MCP 服务后，在客户端依次调用以下工具。将后续示例中的 `baseline` 替换为第一步查到的基线工作区 ID。

| 工具 | 参数 | 检查内容 |
| --- | --- | --- |
| `ecc_project_info` | `{}` | 找到基线工作区，核对工程中已有的 `specTargets`。 |
| `ecc_workspace_status` | `{"workspaceId":"baseline"}` | 核对已完成、失败和待执行的步骤。 |
| `ecc_diagnose` | `{"workspaceId":"baseline"}` | 排查失败原因。先处理本次运行范围及其依赖的预检阻断项和全局安全问题。 |

用下面的参数调用 `ecc_tune_session`。示例要求最差 hold 裕量至少 0.030 ns（30 ps），最多两轮，每轮一个候选，整个会话限时两小时。显式传入的目标会覆盖工程里的同名目标，其他受支持的工程目标仍然生效。

```json
{
  "action": "start",
  "workspaceId": "baseline",
  "plannerMode": "deterministic",
  "objective": "timing",
  "targets": {"minHoldWnsNs": 0.03},
  "maxRounds": 2,
  "candidatesPerRound": 1,
  "maxWallSec": 7200
}
```

后台进程会独立运行。保存返回的 `sessionId`，在后续调用 `ecc_tune_session` 时替换表中的 `<sessionId>`。

| 操作 | 参数 | 最低权限 |
| --- | --- | --- |
| 查询进度 | `{"action":"status","sessionId":"<sessionId>"}` | `read-only` |
| 断线后找回会话，避免重复启动 | `{"action":"list","workspaceId":"baseline"}` | `read-only` |
| 请求取消 | `{"action":"cancel","sessionId":"<sessionId>"}` | `candidate` |

`deterministic` 无需模型凭据。`step_approval` 模式下，宿主确认后用 `ecc_candidate_run` 运行候选。选择 `managed_llm` 时，宿主需配置可执行的 `ECC_TUNE_PLANNER_BIN`，供后续轮次从本地审核过的候选列表中选择索引。默认的 `auto` 模式在程序缺失或选择无效时沿用本地排序。

## 如何决定下一轮

新会话使用 17 步流程的基线。PlaceOpt 负责 `placement`、`cts` 和 `routing`。布局阶段包含合法化，插入时钟树后会在 `cts` 内再次合法化。历史 22 步工作区可用于只读诊断和比较。

* 先读取工作区快照和实际参数。额外查询布局步骤的目录，因为全局列表可能缺少步骤限定的参数。已有值、可选范围、只读状态和执行区间都会约束候选。自动规划排除了评分配置 `qor.profile` 和未经当前原生工具验证的 `route.RT.-enable_timing`。
* ICS55 v2 的核心面积利用率指 `floorplan.core_util`。保留已有值和 ECC 给出的默认值。只有尚未布置、按利用率定尺寸、没有可用初值且没有面积上限时，才允许以 0.45 初始化候选。常用区间为 0.40～0.50。布局目标密度 `placement:place.target_density` 与布局、时钟树综合、布线后实测的标准单元有效利用率分别记录。比较时应选择相同步骤。
* 若已提交的布线指标提供 `route_la_total_overflow`，只在分层溢出大于 0 且独立 DRC 大于 1 时尝试降低核心利用率。缺少这项实测时，要求早期全局布线有溢出，且详细布线违规、最终 DRC、最终 LVS 和布线短路计数均超过 1。固定外形、未知尺寸模式或预计超面积预算时保留原值。每次从当前最优实测点降低最多 0.05，自动调整下限为 0.40。没有改善就不会继续沿这个方向扩面积。
* 例如，基线利用率为 0.50，确认拥塞且面积预算允许时，先试 0.45。只有 0.45 被保留为新的参考点且仍有拥塞，后续轮次才可能试 0.40。查看 `decision.coreUtilization` 就能知道本轮是否调整及具体原因。
* 单条 DRC、负时序、单独的早期溢出或 `PRUNE` 提示不会触发扩面积。局部物理问题优先试布局参数。hold 不足优先考虑更高的修复裕量。`timing_opt.hold_margin` 优先采用 ECC 目录中位于本次执行范围内的 `firstAffected`。未指定或超出范围时，按 `routing`、`cts`、`placement` 的顺序选择可用步骤。遇到未知步骤时排除该参数。setup、时钟偏斜、面积和功耗分别考虑综合映射、布局或时钟树参数。不会改 RTL、时钟约束或工艺角。
* 每个候选从同一个基线派生，累积保留已验证改善的改动。会话默认从综合开始，代次工作区保留这个起点。若显式指定 `from`，只会选择该范围内的参数。默认评估到 STA，功耗或 IR 目标需要相应的后续步骤。显式区间无法测量时会说明原因。启用阶段剪枝后，已提交的实际芯片面积超过指定上限才按面积剪枝。

## 预检与签核

`preflightWarnings` 保留范围外的预检问题。评估到 STA 时可以暂缓解决 EMIR 工艺文件缺失问题。显式请求 EMIR 或设置任一 IR 目标时，必须完成 EMIR。

`maxIrDropMv` 延续 v1 行为，检查电源与地线的最大绝对电压偏差。`maxVddDropMv`、`maxVssBounceMv` 分别检查电源压降和地弹。`maxVddDropRatio`、`maxVssBounceRatio` 和 `maxWorstVoltageDeviationRatio` 使用比例，0.05 表示 5%。只有比例时无法判定毫伏目标。合成和探索性模型仅供参考。

需要布线后等价性检查时，基线和候选均按 ECC 的 `physical_signoff` 配置读取 `lec_proven`。可接受已核验的继承证明或明确豁免。过期或未证明视为失败，未知结果表示证据不足。回执中的 `lecReason` 保留 ECC 的原因。

## 如何解读结果

**与新版 ECC 的分工。** 若目录提供 `support`，只把可识别、可推荐且未被原生工具明确排除的参数纳入试验。核对 `firstAffected` 与计划步骤。原生支持为 `unknown` 时，允许按目录试验，实际消费和改善仍待验证。派生之前用只读 `ecc report tuning --set` 检查同一基线版本的累计修改。无效、无变化或起点不一致时以 `parameter_preview_failed` 停止。候选的 `parameterPreview.firstAffected` 表示最早受影响步骤，实际执行仍遵循请求范围。

预览通过且双方都有时序角数据时，用 `ecc report tuning --compare` 核对来源，返回 `projectComparison`，获选点还会显示 `bestProjectComparison`。不兼容、证据不足或报告无法核实时停止并保留工作区，返回 `project_comparison_failed`。`observational` 只能用于探索。`gate=blocked` 或 `eligibility=excluded` 的结果不能作为已达标点。旧版缺少支持字段或不识别预览命令时，仍执行本地输入和参数检查，不宣称获得 ECC 核验。调参器不执行报告中的其他建议。

支持工具与工艺摘要的 ECC 版本可以在运行基线和启动宿主前都设置 `ECC_TUNING_VERIFY_INPUTS=1`，并显式绑定同一 `ECC_PDK_ROOT`。独立包只转发宿主明确设置的 `1`。核验会增加启动读取量，无法补齐历史代次缺失的证据。

| 回执字段 | 含义 |
| --- | --- |
| `baselineGoalSatisfied` | 基线已完成目标阶段并达到本次检查要求。默认均衡目标满足时返回 `baseline_satisfied`，不创建候选。 |
| `decision` | `focus` 和 `coreUtilization` 说明本轮优先处理的问题和核心利用率决策。`referenceWorkspaceId` 和 `currentValues` 记录本轮参考工作区及待改参数的当前值。每个候选的 `params` 给出相对于原始基线的完整调参差异。 |
| `progress` | 候选已完成的步数、总步数、最后完成步骤和首个待完成步骤。取自已提交的快照。STA 进度事件还可提供 `completedCorners` 和 `totalCorners`。 |
| `bestCandidateWorkspaceId`、`bestComparison` | 本次搜索保留的参考点及选取依据。没有合格候选时为 `null` 和 `baseline`。并列时保留已有参考点。基线缺少必需证据时，第一个完整测量点可标为 `first_measurement`。 |
| `improvedOverBaseline` | 有完整基线且获选候选标为 `improved` 时才为 `true`。仅物理违规减少却加重时序违例的点为 `physical_progress_only`，允许继续试验，此标志为 `false`。 |
| `lastTimingTradeoff` | 最近一次时序取舍的候选、参考点、参数、判定、退化指标和前后数值。即使候选已清理，这条说明仍会保留。 |
| `goalCheckSource`、`goalCheck` | 指明被检查的是基线还是最佳候选。缺失证据显示为 `null`。 |
| `goalCheck.advisories` | 记录本次评估范围内仍存在的转换时间、电容、扇出违规及合成 IR 模型。即使本次目标达标，这些项仍需审查。 |
| `bestGoalSatisfied` | 最佳候选满足目标。没有获胜候选时始终为 `false`。 |
| `lastFailure`、`stopReason` | 包含可用的失败步骤、脱敏原因、退出码及停止原因。失败工作区可供排查。 |
| `runtimeCheck` | `launcher` 和 `reportedVersion` 分别说明启动时是否取得 ECC 入口文件信息和版本报告。旧 CLI 不提供可用版本时，只能检查入口文件。 |
| `adoptRequiresConfirmation` | 自动会话只管理隔离的候选，采纳修改需要单独的人为确认。 |

## 采纳前如何复核

`status=completed` 也可能表示时间用尽（`wall_limit`）、达到轮数上限（`max_rounds`）或连续多轮没有进展（`stagnation`）。先看 `stopReason`。若为 `baseline_satisfied`，说明基线已达标，没有候选需要采纳。其余情况分别检查 `improvedOverBaseline` 和 `bestGoalSatisfied`，确认候选是否比基线好、是否达到目标。

若 `bestCandidateWorkspaceId` 存在且非空，用它替换下表中的 `<candidateId>`。先比较两个工作区并检查签核报告，再预览要采纳的参数。

| 工具 | 参数 | 最低权限 |
| --- | --- | --- |
| `ecc_compare_workspaces` | `{"workspaceId":"baseline","otherWorkspaceId":"<candidateId>"}` | `read-only` |
| `ecc_read_report` | `{"workspaceId":"<candidateId>","report":"signoff"}` | `read-only` |
| `ecc_candidate_adopt` | `{"workspaceId":"baseline","candidateId":"<candidateId>","dryRun":true}` | `workspace-write` |

开头示例中的 `candidate` 权限允许前两项操作。即使只预览采纳，也要通过已获 `workspace-write` 授权的宿主调用。与用户核对预览返回的 `sets` 和 `unsets`，确认后再应用修改。

## 如何比较候选

比较依据包括可用的最差 setup 和 hold、违例路径、DRC、LVS、天线、布线后等价结果以及时序角覆盖。默认物理流程保留 setup、hold 非负和 DRC 为零的目标。还会核对来源、保存的设计信息、PDK 绑定、工作区 `origin` 中复制的文件及快照记录的参数。候选允许单独关闭绘图和重定位工作区内部文件。旧快照缺少输入时会标出仅按指标比较。不同版本的工具、PDK 外部文件内容和外部依赖仍需单独确认。

**同时看 WNS、TNS 和违例数。** 已通过的门槛要继续满足，不能新增 ECC 报告的质量阻断项。优先降低 DRC、LVS 和天线违规合计。合计未减少时，即使最差裕量改善，只要 setup 或 hold 的负裕量加重、TNS 更负或违例增多，这类本可胜出的候选会标记为 `timing_tradeoff`，下一轮仍从已有最优点出发。正裕量在目标允许的范围内可以消耗。参考点已提供的时序指标在候选中缺失，或预期角数不同，均不能选优。ECC 的违例数可能是各角累计值，同一路径可能在多个角重复出现。

若 DRC、LVS 和天线违规合计减少，已失败的时序项却比原始基线更差，`physical_progress_only` 允许规划器在拥塞证据仍成立时从该点再降一档。即使下一轮相对这个中间点改善，也必须重新和原始基线比较。单凭保留了工作区或存在 `bestCandidateWorkspaceId` 不能推荐采纳。

## 保持执行环境一致

运行 `ecos-agent doctor` 检查 PlaceOpt 是否可用。Agent 依次检查 `ECC_PLACEOPT_BINARY` 指定的绝对路径、`$CHIPCOMPILER_ECC_PLACEOPT_ROOT/bin/ecc-placeopt` 和可信 `PATH` 中的 `ecc-placeopt`。

不同 CPU 亲和性可能让 ECC 在派生候选时重新计算 PlaceOpt 在布局、时钟树综合和布线阶段的默认线程数。建议创建基线、运行基线和启动宿主时使用相同的资源预算。宿主显式配置的正整数环境变量 `ECC_THREADS` 会传给本地 ECC 和调参进程。Agent 不会自行增加 CPU 配额或把线程数作为调参项。

多人并行开发时，建议通过 `--ecc-bin` 指向稳定构建。新会话在派生候选前、配置后、自动执行前、评估后和自动清理前复核 ECC 入口文件属性及可用的 `ecc version --json` 标识。若入口被替换、已知版本改变或无法再读取，返回 `ecc_runtime_changed`，停止后续试验并保留现场。已启动的任务会在返回时核对，发现不一致的结果不参与排名。`lastFailure.phase` 标明发现阶段。等待逐轮批准时仅轮询入口文件属性。检查不能验证历史基线的构建来源、无版本变化的依赖替换、两次检查之间发生又恢复的变化或外部手动执行的工具，请另外固定和记录工具链。

会话在应用参数后、自动启动每个候选前和评估完成时核对输入及参数。发现未计划的改动时保留工作区并停止。`lastFailure.phase=before_run` 表示该候选尚未执行，`after_run` 表示结果不能选优。`parameter_mismatch` 若附有 `threadChanges`，逐项核对 `expected` 与 `observed`、启动环境和步骤级覆盖值。纠正宿主配置后再开新会话。不要放宽输入检查、改写旧结果或把不一致的运行计入改进幅度。

ECC 在载入设计后才会填入部分自动生成的 IO 约束。对有原始时钟输入、带 ECC 生成标记且明确等待载入设计的 `pre_CTS` 和 `post_CTS` 脚本，建候选时先核对文件名与绑定，排队期间也检查脚本是否被改动。原始 RTL 和时钟输入始终核对内容。运行成功后只有全部生成文件也与基线一致，候选才有资格选优。

## 检查保留的工作区

会话保留最优候选及失败候选。核对来源和版本后，会话会清理其他已评估的临时工作区，轮次中的 `removed` 表示已清理。未达到目标的最佳点也可作为下一轮参考。若需要完整保留所有试验产物，请用 `ecc_candidate_create` 和 `ecc_candidate_run` 分别管理工作区。

`ecc_diagnose`、`ecc_read_report`、`ecc_workspace_status`、`ecc_param_list` 和比较工具会为超长结果保留关键字段，并标出 `truncated`。可根据 `stepId` 或 `step` 缩小查询。参数目录仅说明配置接口可接受的内容，实际效果需要看候选提交的产物和指标。

`workspace_reuse_failed` 表示 ECC 拒绝已提交的输入路径。检查来源与候选的代次记录。若预算允许，可在新会话中明确从 `synthesis` 开始。不要改写已封存的响应文件。达到 STA 目标只说明本次评估通过。仍需检查电气告警、功耗、IR 模型、Harden 和项目要求的签核项。用 `ecc_read_report` 的 `report: "signoff"` 查看 ECC 的实际签核检查。`irModel: "synthetic"` 表示使用占位技术模型，IR 数值仅供工程试验。
