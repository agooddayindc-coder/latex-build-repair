# latex-build-repair 使用说明

面向「LaTeX 写作与编译」的可参赛 Agent Skill，核心是把**编译修复**做成闭环：
不仅能定位报错，还能说明**哪一条才是根因、改动会影响哪些地方、多遍编译是否真的收敛、
以及怎么让别人复现同一份产物**。

三句话概括差异：

1. 不是把 `.log` 从头念到尾，而是给出「首错 → 级联」的因果链；
2. 不是「编译绿了就算完」，而是用退出码 + PDF 存在 + 无 rerun + 无未定义引用 +
   `.aux`/`.bbl` 哈希不变五项合取判定收敛；
3. 不是「删掉报错的行让它过」，而是有机器可查的删除守卫（引用/图表/公式/label/正文长度
   任一下降即拦截）。

## 依赖

- Python 3.8+，**仅标准库**（`json` / `hashlib` / `subprocess` / `re` / `difflib`）。
- TeX 发行版可选：有 `latexmk` 时优先 `latexmk -pdf`，否则按
  `引擎 → bibtex/biber → 引擎 → 引擎` 手工多遍；一个引擎都没有时进入
  `missing_runtime`，静态检查照常工作。
- 无网络依赖，无第三方包，不含二进制文件。

命令统一写 `python3`。若环境没有 `python3`，先执行
`command -v python3 || command -v python`，用打印出来的解释器替换即可。

## 调用顺序

```bash
# 0) 资源与合规自检（文件数、单文件大小、符号链接、编码、路径泄漏）
python3 scripts/audit.py

# 1) 静态检查（不需要 TeX）
python3 scripts/lint.py --root /app/work --out /app/output/lint.json

# 2) 编译并记录轮次
python3 scripts/build.py --root /app/work --out /app/output/build.json \
        --deadline 300 --max-rounds 4

# 3) 解析日志（.log 与 BibTeX/biber 的 .blg；样本统一加 .txt 后缀，见下方说明）
python3 scripts/logparse.py --log /app/work/main.log --out /app/output/log.json

# 4) 生成按修复顺序排列的计划
python3 scripts/fixplan.py --lint /app/output/lint.json --log /app/output/log.json \
        --build /app/output/build.json --out /app/output/fixplan.json

# 5) 删除守卫（改动前后对比，违规时退出码 2）
python3 scripts/fixplan.py --lint /app/output/lint.json \
        --guard /app/work/before.tex /app/work/after.tex --out /app/output/guard.json

# 6) 应用五类机械修复：改宏名拼写 / 补宏包 / 重命名被遮蔽的 label / 补 \end / 补列定义
#    带备份与回滚；--verify 会重新编译，错误数上升就整体还原
python3 scripts/apply.py --root /app/work --lint /app/output/lint.json \
        --log /app/output/log.json --build /app/output/build.json \
        --verify --out /app/output/apply.json

# 7) 汇总 result.json（保留 output_contract 全部字段）
python3 scripts/report.py --case /input/case.json --build /app/output/build.json \
        --lint /app/output/lint.json --plan /app/output/fixplan.json \
        --apply /app/output/apply.json --log /app/output/log.json \
        --outputs-dir /app/output --out /app/output/result.json
```

一次性离线验证（不需要 TeX，会真的跑完 1–7 并打印摘要）：

```bash
python3 examples/demo.py            # 生成到临时目录
python3 examples/demo.py --check    # 额外断言预期结果（数量随样本增长），失败则退出码 1
python3 examples/demo.py --out demo-out   # 想保留产物时指定目录
```

## 产物说明

| 文件 | 内容 |
|---|---|
| `lint.json` | `issues[]`（severity / code / file / line / message / hint）+ `labels` / `refs_used` / `bib_keys` |
| `build.json` | 引擎与版本、bib 后端、逐轮命令/退出码/耗时/日志哈希/aux-bbl 哈希、收敛判定、宏包清单、字体、产物 sha256 |
| `log.json` | `first_error`、`errors[]`（含 `cascaded` / `caused_by`）、`warnings[]`、`rerun_required`、`summary` |
| `fixplan.json` | `policy`、`stages`、`plan[]`（根因 / 最小改动 / 风险 / 影响面 / 验证命令 / needs_human）、`suppressed[]` |
| `result.json` | `case_id`、`status`、`build`、`compile_evidence`、`changes`、`lint_summary`、`sources`、`uncertainty`、`artifacts`、`policy_compliance` |
| `guard.json` | 改动前后指标（字数/引用/ref/图表/公式/label）与 `violations[]` |

`result.json` 的字段规则：`output_contract` 的每个键**原样保留**；如果 Skill 自己的字段
与合同键同名，合同值优先，Skill 值移入 `skill_fields`，并在 `contract_conflicts` 里记一条，
不会静默覆盖。

## 边界（明确不做什么）

- 不写论文的科学内容，不生成或臆造参考文献条目、数据与结论。
- 不为了编译通过而删除正文、图表、引用、公式。
- 不为单个报错更换文档类或编译引擎（换引擎会改变字体度量与断行，属于全局决策）。
- 不加载"看起来能用"但环境未确认的宏包；这类条目一律 `needs_human: true`。
- 静态检查无法判断某个宏是否由文档类定义，日志解析也无法替人判断"哪条才是真正的错"，
  因此两者分开输出、再由 `fixplan` 合并，而不是假装单工具全知。
- 找不到 TeX 时如实返回 `missing_runtime`，绝不伪造编译成功。

## 目录结构

```
latex-build-repair/
  SKILL.md                      平台契约、六步流程、输出字段、示例、守卫
  README.md                     本文件
  references/error-catalog.md   错误类别表（pattern / 根因 / 最小修复 / 禁止做法 / 验证）
  references/workflow.md        阶段划分、决策规则、预算分配、降级矩阵、交付清单
  scripts/build.py              编译编排：识别主文件/引擎/bib 后端、轮次、收敛、构建指纹
  scripts/logparse.py           .log/.blg 结构化解析：首错、级联抑制、rerun、专项采集
  scripts/lint.py               无 TeX 静态检查：括号/环境/数学/交叉引用/引用/表格/结构/编码/模板
  scripts/fixplan.py            合并排序、影响面、四条硬约束、删除守卫
  scripts/report.py             result.json，合同字段保真
  scripts/audit.py              资源上限、编码、路径泄漏、裸 python 自检
  scripts/selftest_build.py     注入假引擎，离线验证轮次/收敛/失败判定（无需 TeX）
  examples/demo.py              离线端到端演示（--check 断言）
  examples/broken-article/      埋了 12 处缺陷的最小工程（含 refs.bib、sections/、figures/、template-manifest.json）
  examples/sample-logs/         4 份 .log.txt + 3 份 .blg.txt 真实格式样本（扩展名加 .txt 才能过预检）
```

## 版本与自查

- 版本：1.0。
- 资源上限自查：`python3 scripts/audit.py` 会打印文件数、单文件最大值、总大小、符号链接数，
  并检查非 UTF-8 文件、Windows 绝对路径、个人目录路径与裸 `python` 调用。
- 语法自查：`python3 -m py_compile scripts/*.py examples/demo.py`。
- 编排自查：`python3 scripts/selftest_build.py`（用假引擎验证「收敛=complete / 硬错=failed /
  不收敛=partial」三条路径，并核对产物哈希与首错定位）。
- 行为自查：`python3 examples/demo.py --check`（含 lint 计数、首错类别、级联抑制、
  biber/bibtex 识别、模板清单、计划排序、删除守卫、合同字段保真，全部断言失败即退出码 1）。

## 实测记录

在 Windows + **MiKTeX 25.12（pdfTeX 4.23）** 上做过一次真实编译验证：

- `latexmk` 在 PATH 上但启动即失败（MiKTeX 的 latexmk 是 Perl 脚本，本机没有 perl）。
  `build.py` 探测 `latexmk -v` 后自动回退到手工多遍，`runner_reason` 记录
  `latexmk needs perl, which is not installed`，并照常产出可读日志——修掉了「有 latexmk
  却没日志、直接报 failed」的问题。
- 干净工程（article + amsmath + booktabs + natbib + bibtex）：3 轮引擎编译（含 bibtex 共 4 次
  子进程）收敛，`status=complete`，`main.pdf` 111,326 字节，PDF/aux/bbl/log 四个产物都带 sha256。
- 埋错工程：首错 `undefined-control-sequence` 定位到 `main.tex:26`，7 条硬错误全部带
  准确 file:line 与类别（`env-mismatch`、`alignment`、`math-syntax`、`missing-math-shift` 等），
  重复报错折叠为级联，`fixplan` 产出 14 条（11 阻断、3 收敛、2 需人工）。
- 这些数字来自本机一次真实运行，**不是平台固定案例的结果**；评测机的 TeX 版本与日志格式
  可能不同，`logparse` 以 `-file-line-error` 优先、文件栈兜底。

## 可复现性说明

`build.json` 记录：引擎名与 `--version` 首行、`kpsewhich --version` 首行、latexmk/bibtex/biber
是否存在、完整命令序列、每轮耗时与日志哈希、宏包清单（导言区 + 日志加载记录）、声明的字体、
以及 PDF/aux/bbl/log 的 sha256。他人按这些字段安装同一 TeX 发行版并执行同一命令序列，
即可核对产物是否一致；若不一致，差异会体现在 `artifacts[].sha256` 上，而不是靠口头保证。
