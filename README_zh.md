# Water Agent Governance Framework (WAGF)

**在語言模型 agent 的水資源決策改變你的模擬之前，先檢查這些決策。**

[![Tests](https://github.com/WenyuChiou/WAGF/actions/workflows/test.yml/badge.svg)](https://github.com/WenyuChiou/WAGF/actions/workflows/test.yml)
[![Python tested: 3.10–3.12](https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12-blue)](.github/workflows/test.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)

![WAGF：在 LLM agent 的水資源決策改變模擬之前，先以規則檢查](docs/figures/wagf-cover.svg)

WAGF 是一個 Python 框架，給想把語言模型（LLM）agent 放進模擬的水資源建模者使用。它位在 agent 和你的水資源模型之間：每個提出的決策都先用你寫的規則檢查，沒通過的決策會連同原因退回給 agent，每一步都留下記錄。

[快速開始](#快速開始) · [接上你自己的模型](#接上你自己的水資源模型) · [教學](docs/tutorial/README.md) · [使用手冊](docs/index_zh.md) · [範例](examples/README_zh.md)

[English](README.md) | 繁體中文：教學、架構、參考資料與各案例說明目前只有英文版。

## 為什麼要檢查決策？

語言模型 agent 可能先說水非常缺，接著卻要求更多用水。它也可能要求超過自己水權的水量，或水庫放不出來的水。沒有檢查的話，這樣的決策會直接進到水資源模型裡。

下面是一次真實執行的 audit 記錄裡的一個決策（透過 Ollama 使用 gemma3:4b，灌溉範例中一位模擬的用水者），保留英文原文。它用來說明檢查怎麼運作，不是研究結果：

```text
MohaveValleyIDD, year 2
Attempt 1  water scarcity: H (scarce)   decision: increase_demand
  Blocked: "Demand increase blocked under the rule on increases under scarcity:
  at the start of this decision you judged water to be scarce this year, and a
  larger request when water is scarce draws more from a supply you share with
  other users."
Attempt 2  water scarcity: H (scarce)   decision: maintain_demand   -> approved
```

## 運作方式

<p align="center">
  <img src="docs/architecture.png" width="640" alt="WAGF 框架：Context Builder 把狀態、記憶和可選的行動交給 LLM agent；agent 提出用水行動；Parser 和 Validator 檢查，沒通過就連同規則的回饋退回；最後的行動在環境裡執行，水文事件和行動結果進入記憶與反思；Auditor 記錄每一步">
</p>

| 你提供 | WAGF 負責 |
|---|---|
| 水資源模型：Python 程式、BMI 模型、既有的資料檔，或外部程式 | 依照合約和它交換數值；合約寫明每個數值的單位、範圍與時間點，並檢查範圍 |
| agent 可以選的行動 | 把行動放進 prompt，並讀出回答 |
| 規則：物理限制、制度要求，或 agent 自己的評估 | 檢查每個提案、說明原因、讓它重試，最後才採用你設定的預設行動 |
| 語言模型，本機或雲端都可以 | 呼叫模型，並記錄每次呼叫、提案、違反的規則與最後執行的行動 |

## 快速開始

需要 **Python 3.10+**。這個示範不需要下載模型，也不需要 GPU 或 API key。

**1. 安裝。** 安裝和執行請用同一個 Python。

```bash
git clone https://github.com/WenyuChiou/WAGF.git
cd WAGF
python -m pip install -e ".[analysis]"
```

在 macOS/Linux 上，若沒有 `python`，請改用 `python3`。[安裝檢查](docs/guides/readme_reference.md#check-your-python-setup)可以確認安裝是否成功。

**2. 執行示範。** 一位操作員操作一座玩具水庫四年。操作員的回答是事先寫好的（內建的 **mock model**）。每次執行都請用新的輸出目錄。

```bash
python -m broker.run examples/reservoir_control/config/reservoir_agent_types.yaml --model mock --years 4 --seed 42 --output .tmp/readme-reservoir
```

操作員每年都要求放出全部需水量。第 3 年，規則攔下這個要求，因為水庫會低於死庫容（dead pool）。操作員接著改要求一半的需水量，這次通過並被執行：

```text
Block and repair in this run:
Year 3, agent OPERATOR:
  attempt 1  BLOCKED: set_release (requested release_target=0.75) breaks dead_pool_violation: storage_unclamped >= 6.0 does not hold; the model projects storage_unclamped=5.43401 at sub-step 6 of 12 (copy projection).
  attempt 2  APPROVED: set_release at 0.5 of demand
  executed   toy reservoir release target: 0.750 -> 0.375 maf/month
  effect     storage 7.543 maf at year 3, 6.362 maf at year 4 (dead pool 6.000 maf)
```

**3. 看記錄。** 打開輸出目錄裡的 `operator_governance_audit.csv`。第 3 年那一列的 `status` 是 APPROVED、`retry_count` 是 1、`failed_rules` 是 `dead_pool_violation`。完整的原因在 `raw/operator_traces.jsonl`。

**4. 換成真實模型。** 安裝並啟動 [Ollama](https://ollama.com)，然後執行：

```bash
python -m pip install -e ".[llm,analysis]"
ollama pull gemma3:4b
python examples/single_agent/run_flood.py --model gemma3:4b --years 3 --agents 10 --output results/flood_first_run
```

也可以用雲端模型，見[本機與雲端模型](docs/guides/readme_reference.md#local-and-cloud-models)。

## 接上你自己的水資源模型

一個命令就會寫出一個能跑的小案例：設定檔、prompt、暫代的水資源模型（`world.py`），以及測試用的固定回答。

```bash
python -m broker.tools.scaffold_domain my_water_model --skills increase_release,maintain_release,decrease_release
python -m broker.tools.validate_prompt examples/my_water_model_demo/config/agent_types.yaml
python -m broker.run examples/my_water_model_demo/config/agent_types.yaml --model mock --years 1 --agents 1
```

接著把暫代的部分換成你自己的模型、行動與規則：

1. [新增自己的領域](docs/guides/HOW_TO_ADD_A_NEW_DOMAIN.md)：狀態、prompt、規則與行動。
2. [耦合指南](docs/COUPLING_CONNECTORS.md)：接上既有的模擬模型。
3. [治理指南](docs/guides/governance_layers.md)：寫會攔下提案的規則，或只發出警告的規則。

如果你的 agent 只選行動、不需要說明評估，在第一個命令加上 `--physical-only`。如果你使用 Claude Code 之類的程式助手，本 repository 有給它用的[逐步說明](docs/AI_ASSISTED_SETUP.md)。

## 可以用來做什麼

- **比較有規則和沒規則的執行。** 看[規則改變了什麼](docs/guides/rule_effect_guide.md)：水資源模型的結果差多少，以及 agent 自己的選擇差在哪裡。
- **測試一條規則怎麼起作用。** 一次一條規則，可以只告訴 agent、只檢查、兩者都做，或都不做。[規則模式](docs/guides/governance_layers.md)
- **追查每個決策。** 提出和執行的行動、被退回的嘗試與原因，依 agent 類型各放在一張表。[Audit schema](docs/AUDIT_SCHEMA.md)
- **讓 agent 記得過去。** 先前的缺水或洪水可以進到後續的 prompt。[記憶](docs/modules/memory_components.md) · [反思](docs/modules/reflection_engine.md)
- **中斷後接著跑。** `python -m broker.run` 和灌溉範例可以記錄模型呼叫並從那裡接續；洪水範例不行。[續跑教學](docs/tutorial/05-resume.md)

## 範例

| 範例 | agent 和水怎麼互相影響 | 說明 |
|---|---|---|
| 玩具水庫 | 一位操作員決定放水量；蓄水量決定隔年能做什麼。 | [水庫 README](examples/reservoir_control/README.md) |
| 洪水調適 | 單向：洪水影響家戶決策；家戶不會改變洪水。 | [洪水 README](examples/single_agent/README.md) |
| 科羅拉多河灌溉 | 雙向：用水者的申請量改變 Lake Mead，水位又改變配水量與後續的 prompt。 | [灌溉 README](examples/irrigation_abm/README.md) |

[範例總覽](examples/README_zh.md)有洪水和灌溉案例的簡短 mock 命令，也列出其他資料夾。

## 限制

- 通過規則，不代表 agent 的行為像真實的用水者，也不代表你研究的假設成立。WAGF 只檢查你的規則寫了什麼。
- 重試用完時，預設行動會直接執行，不再檢查一次。
- 用真實模型時，即使 seed 相同，結果也可能不同。請比較多個 seed。
- 灌溉範例用的是科羅拉多河模擬系統（CRSS）的簡化替代模型。要用真實用水者執行，需要本 repository 沒有附上的 CRSS 資料，見 [DATA.md](DATA.md)。

## 文件

| 問題 | 閱讀 |
|---|---|
| 如何執行、加規則、看記錄、耦合模型與續跑？ | [教學](docs/tutorial/README.md) |
| 各部分如何組合在一起？ | [架構](ARCHITECTURE.md)、[repository 地圖](docs/REPO_MAP.md) |
| 有哪些設定？ | [設定參考](docs/references/yaml_configuration_reference.md) |
| 提案被退回時，怎麼告訴 agent 原因？ | [重試回饋指南](docs/guides/retry_feedback_guide.md) |
| 如何設計並檢查一項研究？ | [實驗設計](docs/guides/experiment_design_guide.md)、[校準](docs/guides/calibration_guide.md) |
| 如何設定模型並檢查可重現性？ | [水資源模擬參考](docs/guides/readme_reference.md) |
| 出問題時怎麼辦？ | [疑難排解](docs/guides/troubleshooting_guide.md) |

## 引用方式

套件版本為 0.7.0。請引用此軟體，並記錄你用的版本與 commit：

```bibtex
@software{wagf,
  author  = {Chiou, Wenyu and Yang, Y. C. Ethan},
  title   = {Water Agent Governance Framework (WAGF)},
  year    = {2026},
  version = {0.7.0},
  url     = {https://github.com/WenyuChiou/WAGF}
}
```

範例所依據的已發表研究，列在[參考指南](docs/guides/readme_reference.md#related-publications)。

## 參與貢獻

請先閱讀 [CONTRIBUTING.md](CONTRIBUTING.md) 與 [broker invariants](broker/INVARIANTS.md)。回報錯誤時，請附上你的命令、設定與錯誤輸出。開發時的檢查見[測試與可重現性](docs/guides/readme_reference.md#testing-and-reproducibility)。

## 授權條款

[MIT](LICENSE)。
