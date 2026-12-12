<!-- 12-13: the user's paper-research document (claude.ai artifact 3VxXdVBnoNVHG9zoJpZdhC) proposed seven priority items; seven read-only checks against the code, docs/m26.md, data/memory.db and the logs, then this summary. Nothing is built; the user decides. The per-item reports follow the summary. -->

# 論文研究：哪些可以加進 Aether（晨間摘要）

## 一句結論
7 項建議裡，只有 1 項值得現在就做：訪客說的話被記成「使用者說的」（merge-rules 的縮小版）。另外 2 項等 12-22 長跑結束再做：一是目標要由程式核實才算完成，二是記憶檢索去重複、減輕「越常被想起的越常被想起」。其餘 4 項不做，或者只留一個小尾巴到 12-22 之後。
建議順序：① 訪客發言標記（現在）→ ② 目標由程式核實（12-22 後）→ ③ 記憶去重與不再強化夢境回想（12-22 後）。

## 總表

| 項目 | 問題在 Aether 裡是否屬實（證據） | 已有的東西 | 要改什麼（約幾行） | 怎麼量成效 | 建議 |
|---|---|---|---|---|---|
| merge-rules（記憶合併規則） | **屬實，但起因不是合併。** reflection.py:44-46 把每句 User.Input 都寫成「使用者：…」，沒有看 `visitor` 欄位。12-10 到 12-12 的對話全是訪客（48 筆 "(visitor):"，0 筆 "User:"），可是 Cognition 的 17 筆事實裡有 13 筆寫成「使用者」。id 370、371（12-12 10:37）寫的是「使用者 Claude…」，也就是 12-08 修過的錯又回來了。至於 sleep 的部分：它不會把記憶兩兩合併，只會替每天寫一則摘要 | M30 的 said_by_user、"<名字> (visitor):" 標記、VISITOR_TAG；M36 的 origin 欄位 | reflection.py 讀 visitor，寫成「Claude（訪客，不是使用者）：」，約 3 行；attention.py:78 規則加一句，1 行；tests/test_m2.py 加一個測試 | 改前：13/13 錯標。改後：重啟以後新增的 Cognition 記錄中，凡是那一小時沒有 "User:" 卻寫了「使用者」的，應為 0 筆（一條 SQL 就能查，每次訪客來後查一次） | **現在可加**（只做這個窄版）。舊的錯誤記錄（138-140、216-218、247-249、370-371、415-416、148、149）要不要清，**需要你決定** |
| goal-checks（目標由程式核實／記憶多樣性） | **目標的部分屬實。** goals.py:188-205 和 reading.py:145-168 都是模型自己說 DONE 就算完成。9 個目標裡 6 個標成「達成」，其中 2 個行為目標各只做了 1 步、設定後約 2 分鐘就「達成」（12-11 13:16→13:18、12-12 00:02→00:04）。目標 9「鴛鴦鴕」的名字是筆記把 따오기（朱鷺）寫錯產生的（書架/生物學奇觀.md:3）。**記憶的部分只算部分屬實。** 87%→70% 是 m13 的 60 天模擬結果，不是長跑實測。實際 memory.db 中，前 5% 的記錄佔了 57% 的回想次數；同一則「請記住：照顧你的人…」存了兩份 | MAX_STEPS=3、LIFETIME 7 天、misses≥3 就放棄、重複文字檢查；access_count 已經有；puzzles 和每日 exam 由程式判分 | 目標約 25 行：TASK 至少要 2 步完成；閱讀目標的主題詞要出現在讀過的標題或筆記裡，否則標成「unverified」。記憶約 15 行：對 search 結果做 MMR 去重（cosine 約 0.85），先離線評估 | 目前「10 分鐘內或 1 步就達成」佔 2/6；一週內比較 goal_reached 和 goal_unverified 的數量。記憶看前 5% 的回想佔比（現在 57%）、從未被回想的比例（現在 86%），離線跑 learning_eval 的 salience | **12-22 後** |
| replay（睡眠重播改成 Gain×Need） | **前提不成立。** 睡眠不按顯著度挑記憶：replay 取最舊的 8 個未解驚訝（component.py:449），dream 是隨機抽 3 則（sleep.py:107）。富者越富確實存在，但起因是白天回想：每次命中 access_count +1，而 access_count 會拉長半衰期（longterm.py:96、301），每則訊息最多碰到 10 則記憶 | 保留曲線、遺忘、整合、學出來的 salience、Memory.Associate | 可選：夢境回想不加 access_count（約 5 行）；夢的種子偏向從未被回想的記憶（約 6 行） | 前 10 名的回想佔比（現在 66%）、從未回想比例（86%）。每天只睡 1-2 次，12-22 前量不出差異 | **不做**（原提案）。可選的小改併入第 ③ 項，12-22 後做 |
| sound-novelty（聽覺新奇度） | **被誇大，方向也說反了。** 8 筆 heard 的 novelty 是 1.0、1.0、0.0、0.313、0.0、0.051、0.689、0.396：音樂之間的分數偏低，不是一直觸發。Carmen、Meydän、BP 和弦三者的距離只有 0.07-0.08，在分類器眼中確實是同類。聽覺 novelty 不影響任何行為，只寫進紀錄（drives/hearing.py:95,108,110） | 有 novelty() 函式（library.py:129-147），註解已寫明「等真實音庫再量」；同一段聲音不會重聽；Aether 自己作的曲不算 novelty | 第一步：讀 catalogue.db 看最近鄰距離的分佈，改 alike/unrelated 兩個常數（約 2 行）。必要時改用百分位刻度（約 10 行，參考點少於 30 個就沿用舊算法） | 比較改前改後 lifelog 中 novelty 的分佈：目前 8 筆裡有 3 筆 ≤0.05，平均 0.43。也可以拿舊資料重算一次對照 | **12-22 後**（那時約已聽 60 段）。IDyOM 和習慣化**不做** |
| tool-status（工具結果前加狀態行） | **大致不屬實。** 文件引用的三件捏造都不是從工具結果來的：12-11 那次聊天根本沒有工具結果；12-12 Austen 那次是程式輸出經 system 前文注入、只給最後 500 字，M36 已用 squeeze 修好；12-08「沒存卻說記下了」是沒呼叫工具，當晚已用 reflex 修好。M36 之後沒有再記到捏造程式輸出的事件。AetherLM 自己發起的工具呼叫只有個位數 | describe() 每個結果都以 status/code/message 開頭（toolloop.py:194-202）；截斷有標記；注入段落寫明「What it really printed」；記憶帶 origin，規則要求程式輸出必須來自 saw 記憶 | 只剩兩個小缺口：a) VM.Run 失敗時 status 仍是 COMPLETED（vm/component.py:275），注入段落要寫出「失敗（exit N）」或「什麼都沒印」，約 5-8 行；b) exam 加 2-3 題「你的程式〈X〉印了什麼？」 | 用 b) 那幾題的得分，加上 m26 裡訪客抓到捏造的次數 | **不做**（原提案）。a)、b) 留到 12-22 後，因為 b) 會讓 exam 從 12-12 起的 6/15 基線失去可比性 |
| prefix-cache（重排 prompt 以命中快取） | **部分屬實，但修不了。** 快取命中率低（12-12 為 4483/44440），可是 Qwen3.5-9B 是混合遞迴模型（GGUF 的 arch 是 qwen35，帶 ssm.* 鍵），只能接續整段舊 prompt，或接續相距至少 8192 token 的 checkpoint。Aether 的 prompt 約 500-1000 token，重排了也不會命中。就算全部命中，G16 每天也只省約 40-100 秒 | meter.py 已經記錄 cached_tokens；接續同一段對話時已經會沿用 slot（m30.md:250）；chat template 本來就把工具放最前面 | 唯一可能有用的：聊天時把回想內容從 system 移到最後一則 user 訊息（component.py:346-355，約 10 行），每輪訪客對話約省 2 秒 | Visitor/LM 的 cached_tokens 佔比 | **不做** |
| llm-gate（思考前先判斷值不值得呼叫模型） | **不屬實。** G16 上模型只有約 1% 的時間在忙（12-13 01:02：7 次呼叫共 9 秒）。12-10 你要的是讓它更常活動，所以加了 DRIVES_PACE=2 | router.py 的 reflex/focused/full 三條路徑，加上 ValueModel（M11/M13），這本身就是價值閘門；RETRIEVE 已按用途限制回想筆數；subconscious 的 MLP 會先篩一輪 | 不需要新增。12-22 後可以選擇只加記錄：在 longrun_check 印出 router 走了哪條路徑（約 10 行） | — | **不做** |

## 建議先做

**① 訪客發言標記（merge-rules 窄版），現在可以加**
錯誤還在發生，而且量得到（13/13 錯標，12-12 還出現）；修正約 5 行加一個測試，你自己的對話完全不受影響。風險是 9B 模型可能習慣性地繼續寫「使用者」，所以提示詞和逐字稿兩邊都要標清楚，再用 SQL 計數確認。需要重啟一次 daemon，要在閒置、而且沒有待回覆的訊息時進行。舊記錄要不要清，由你決定。

**② 目標完成要由程式核實（12-22 後）**
有 2/6 個目標只走 1 步、2 分鐘就「達成」，鴛鴦鴕還是個不存在的鳥名。現在可以先盯著目標 9：如果它最後被標成「reached」，那就是這一項最直接的證據。風險：標成 unverified 的目標會變多，competence 和情緒訊號可能下降；主題詞比對很粗糙，中、英、韓三種名稱會對不上。驗證方法：用一個永遠回答 DONE 的假模型寫測試，再比較一週內 reached 和 unverified 的數量。

**③ 記憶去重，夢境回想不再強化（12-22 後，合併 goal-checks 記憶部分和 replay 的可選小改）**
同一則記憶存兩份、前 5% 的記錄佔 57% 的回想次數，這兩點都是實測。MMR 去重是最安全的一步；夢境回想不加 access_count、種子偏向從未被回想的記憶，這兩個改動也不經過模型。風險：任何排序改動都會改變每個 prompt 和 exam 的基線，所以要先離線評估，而且不要一開始就套用到聊天路徑。驗證方法：看前 10 名回想佔比（66%）、從未回想比例（86%），以及 exam 分數。

## 暫緩或不做
- **tool-status**：文件引用的三件捏造都不經過工具結果，狀態欄位也已經有了。失敗時標明 exit code、exam 加誠實題這兩個小缺口留到 12-22 後。
- **prefix-cache**：混合遞迴模型只能接續整段 prompt，就算全命中，每天也只省不到 2 分鐘。
- **replay（Gain×Need）**：睡眠本來就不按顯著度挑記憶，沒有東西可以替換。
- **sound-novelty 的 IDyOM 和習慣化**：音庫全是錄音、沒有符號序列，而且本來就不會重聽同一段。重新校準留到 12-22 後。
- **llm-gate**：模型只忙約 1%，價值閘門和回想上限都已經有了。加閘門會減少活動，跟你 12-10 的要求相反。

## 文件裡說錯或過時的地方
- context 大小：現在模型伺服器是 32768，單一 prompt 上限 24576（12-13，commit d176c31）。照 llm-gate 那樣把 prompt 壓到約 4 個 chunk，會重演 12-10 22:53 訪客對話時，Aether 懷疑自己幾分鐘前說過的數字那件事。
- 「工具結果缺狀態導致捏造」：引用的事件都不是從工具結果來的，而且 M36 之後沒有再記到捏造程式輸出。
- 「睡眠合併記憶」：sleep 只是替每天寫一則摘要，舊記錄封存但保留原文，Aether 沒有記憶兩兩合併或更新的操作。
- 「睡眠重播按顯著度挑選」：實際是最舊的 8 個未解驚訝，加上隨機抽 3 則。
- 「記憶保留率 87%→70%」：這是 m13 的 60 天模擬結果，不是長跑實測。
- 「音樂一直觸發 novelty」：方向相反，音樂之間的分數偏低；而且 Aether 自己作的曲本來就不算 novelty。
- 「重排 prompt 可每天省約 88k token」：對混合遞迴模型無效。換算成 G16 的時間約 40 秒，模型的時間主要花在寫回覆，不是讀 prompt。
- 「模型呼叫太多，需要閘門」：G16 上忙碌比例約 1%，真正慢的是單次長呼叫（12-13 00:38 下棋那次 49 秒），不是呼叫次數。

## 相關檔案
- /Users/user/Documents/Aether_LM/src/aether/components/autonomy/reflection.py
- /Users/user/Documents/Aether_LM/src/aether/components/autonomy/attention.py
- /Users/user/Documents/Aether_LM/src/aether/drives/goals.py
- /Users/user/Documents/Aether_LM/src/aether/drives/reading.py
- /Users/user/Documents/Aether_LM/src/aether/components/memory/longterm.py
- /Users/user/Documents/Aether_LM/src/aether/drives/sleep.py
- /Users/user/Documents/Aether_LM/src/aether/hearing/library.py
- /Users/user/Documents/Aether_LM/src/aether/components/lm/toolloop.py
- /Users/user/Documents/Aether_LM/src/aether/components/lm/component.py
- /Users/user/Documents/Aether_LM/docs/m26.md
- /Users/user/Documents/Aether_LM/docs/m30.md
- /Users/user/Documents/Aether_LM/docs/m36.md

---

# 逐項檢查報告（原文）

## tool-status

VERDICT: drop
理由：引用的三件捏造都不是經工具結果發生的，所以在工具結果前加狀態行修不到它們；而會修到它們的部分，現在的程式已經有了。

1. 問題在 Aether 裡是真的嗎？（大致不是）
- 12-11 10:13（m16 f-block 程式）：當時聊天根本沒有工具結果，程式碼只存在 drives 的狀態裡。之後修好的方式是加上 Drives.Program 加 `_on_record` 注入。
- 12-12 11:55（Austen）：程式輸出是透過 system 前文注入的（src/aether/components/lm/component.py:414-421），不是工具結果。當時只給了最後 500 字，全是 #。M36 已用 squeeze 修好（src/aether/textutil.py:8-15，保留頭尾，進度條壓縮並標示「…(N characters left out)…」）。
- 「沒呼叫 Memory.Store 卻說記下了」是 12-08 21:47 的事（m26.md:31），當時根本沒有工具呼叫，也就沒有結果可加狀態。12-08 21:52 已用 reflex 修好（m26.md:33）。
- M36 之後（12-12 11:55 起），m26.md 沒有再記到任何程式輸出被捏造的事件。唯一的新「made up」是 Symphonie fantastique 樂章名（m26 第 269 行），那是知識性虛構，跟工具無關。
- 曝露量很小：audit.jsonl（2916 筆，從 12-08 起）裡，AetherLM 自己發起的工具呼叫只有個位數，例如 VM.Run 4、VM.Story 3、FileSystem.ListDir 3、Memory.Store 2。其餘數百筆是前文檢索（Memory.Search 115、Drives.Status 93…），不經 describe()。
- data/mind/drives.json 裡 20 個存著的程式：輸出空白的 0 個，失敗的 1 個。

2. 已經有的部分
- toolloop.py:194-202 的 describe() 每個工具結果都以 {"status": COMPLETED/REJECTED/…, "code", "message"} 開頭，這就是程式算出的狀態。toolloop.py:120-123 也把狀態記進 tool_uses。
- 截斷有標記：toolloop.py:240 的「…(cut to fit)」，加上 squeeze 的「characters left out」。
- 注入的程式段落寫明「What it really printed」，並附「Describe only what this code does and what it printed」（component.py:418-421）。
- 記憶帶 origin（saw/did/thought），規則是「說程式印了什麼，必須來自 saw it 記憶或眼前所見，否則說不記得」（component.py:596-600）。making.py:203 另存一筆 saw 記錄實際輸出。

3. 真正剩下的小缺口，以及最小改法（可選，12-22 之後）
- a) VM.Run 程式失敗時 status 仍是 COMPLETED，exit code 只出現在 message 裡（src/aether/vm/component.py:275）。注入段落也不區分「印出空白」和「失敗」。改法：describe() 或 component.py:418 在 exit≠0 時加一句「the program failed (exit N)」，輸出空白時加「it printed nothing」。約 5-8 行，在 test_record 加兩個案例。
- b) 衡量：docs/m36.md:46 自己寫了「exam 尚未衡量 honesty about outputs」。在 drives/exam.py 加 2-3 題「你的程式〈X〉印了什麼？」，用 drives.json 裡真實輸出的字串核對。改前改後比這幾題的得分，以及 m26 中訪客抓到捏造的次數。
- 不建議照論文做「要模型先抄 retrieval_status」：9B 模型很可能把這行字漏進給使用者的回覆，改變回覆格式；而且對「根本沒呼叫工具」和「前文注入」這兩條真正出事的路徑無效。

4. 風險
- 要求模型抄狀態：會改變每個工具回合的提示詞和輸出，長跑中段的行為基線就斷了，exam 和訪客的比較也會失真。
- 3a 和 3b 都很小、不改變原有行為，但 3b 會改 exam 的題目集，讓 12-12 起 6/15 的基線失去可比性。所以兩者都留到 12-22 之後再做。

相關檔案：
/Users/user/Documents/Aether_LM/src/aether/components/lm/toolloop.py
/Users/user/Documents/Aether_LM/src/aether/components/lm/component.py
/Users/user/Documents/Aether_LM/src/aether/drives/component.py（program_about，第 582-600 行）
/Users/user/Documents/Aether_LM/src/aether/vm/component.py
/Users/user/Documents/Aether_LM/docs/m36.md

## prefix-cache

VERDICT: drop. The model's design stops this from working, and even a perfect cache would save under a minute a day on the G16.

1. Is the problem real?
- Partly. Cache reuse is low: right now the Drives show 62 of 3691 prompt tokens from cache (daemon status op, 0.26 h of uptime, 7 calls). The 12-12 Mac run in data/longrun/report.md:3145 shows 4483 of 44440 (10%). The first G16 run (report.md:3182, chess) shows 4660 of 12318.
- The claim that reordering would fix it is wrong for this model. Qwen3.5-9B is a hybrid model: the GGUF header says arch qwen35 with ssm.* and full_attention_interval keys, so part of its memory is a recurrent state. llama.cpp cannot cut that state back to a shared prefix. It can reuse only (a) the whole previous prompt, when the new prompt continues it, or (b) a saved context checkpoint at or before the point where the two prompts differ.
- Build b12977 (same on Mac and G16, docs/g16-setup.md:83) keeps checkpoints at least 8192 tokens apart by default (--checkpoint-min-step 8192). Aether's prompts are about 500–1000 tokens, so a stable head of a few hundred tokens never gets a checkpoint. The cache would still miss after reordering.
- The project already found this: docs/m30.md:248-250 says each saved state is about 230 MB because of the recurrent state, that "a conversation still continues from its slot" (5369 of 5894 tokens reused), and that "Aether's activities rarely share a prompt". --cache-ram 0 was set on purpose on 12-09 because the 8 GB prompt cache caused swap (docs/m26.md 12-09 19:55 and 20:11).
- The real gain in seconds is tiny. The Mac ran about 50k prompt tokens in 5.9 h, so about 200k a day, with the model busy 3–4% of the time. The G16 reads prompts at 2193 tok/s (docs/m26.md, 12-13 00:47). The claimed 88k tokens a day is about 40 s a day. Even a 100% cache hit would save about 100 s a day. Writing the replies, not reading the prompts, is where the model's time goes.
- Chat template: confirmed that Qwen3.5 puts the tools first (the "# Tools ... <tools>" block) and the system text after them, inside the GGUF's chat template. That is already the stable-first order for tool-loop calls. It changes nothing above.

2. What already exists
- src/aether/components/lm/meter.py:44-61 counts cached_tokens (from timings.cache_n) for each caller. It shows up in status model_use and in scripts/longrun_check.py:76-79. The measurement is already in place.
- Continuing a prompt already reuses the slot (m30.md:250). The chess retry and tool-loop rounds benefit from it, which explains the 38% cached on the G16 chess run.
- The mood goes next to the user's question, not in the system message (component.py:339-344). Most Drives calls are one-shot: a short fixed system prompt plus one user message (e.g. drives/reading.py:293, drives/play.py:383).

3. The smallest change that could help (if anything)
- The only spot where order matters is chat and visits. component.py:346-355 adds who_am_i, recall and _on_record to the end of the system message, so every turn changes the prefix and all of the history is read again. Moving the recall into the last user message (about 10 lines) would let a turn continue the previous prompt.
- Gain: about 2 s per visit turn on the G16 (a 4000-token history at 2000 tok/s).
- Test: build the messages for two turns and assert that turn 1's prompt is a prefix of turn 2's.
- Measure: the Visitor/LM cached_tokens share in model_use before and after.
- Chess (play.py:383-388): the board and moves sit at the top of CHESS_PROMPT. Moving them down gains nothing because of the checkpoint limit above.

4. Risks
- A 9B model follows the system message and the user message differently. Moving the recalled memories and the self-model out of the system message changes behaviour: honesty about its own record (the 12-09 to 12-10 fixes in _on_record and _check_self_report) could get worse.
- Turning --cache-ram back on, or setting --checkpoint-min-step lower on the G16, is a change to the model server's config. It adds about 230 MB per saved state and brings back the memory risk that was fixed on 12-09.
- Neither change is measurable as a win against noise of under a minute a day. Both touch a long run that is healthy.

5. Verdict
- drop: the hybrid recurrent model only reuses a whole earlier prompt, not a shared head, and the most this could save on the G16 is about 40–100 s a day.
- If visits feel slow after 12-22, the one candidate worth revisiting is moving the recall out of the system message in chat (component.py:346-355), and only with a before/after cached_tokens count.

Files: /Users/user/Documents/Aether_LM/src/aether/components/lm/component.py, /Users/user/Documents/Aether_LM/src/aether/components/lm/meter.py, /Users/user/Documents/Aether_LM/src/aether/drives/play.py, /Users/user/Documents/Aether_LM/docs/m30.md, /Users/user/Documents/Aether_LM/data/longrun/report.md

## goal-checks

VERDICT: add_after_1222 (the goal half is a real problem, but it needs design work and a daemon restart. The memory half is only weakly real here and would change every chat prompt in the middle of the run. One log-only piece is optional.)

1. Is the problem real?
- Goals are closed by the model judging itself. Nothing in the daemon checks anything. goals.py:188-205 (_review) closes a goal on the model's "DONE:" line. reading.py:145-168 (_toward_goal) asks GOAL_DONE_PROMPT (reading.py:45) after 4 readings, and the model again decides "reached".
- Lifelog evidence: 9 goals set, 6 reached, 2 dropped, 1 open. Goals 4 and 6 are behaviour goals ("Distinguish simple queries…", "I will pause to verify facts…"). Each was "reached" about 2 minutes after it was set, after 1 read-only task step (12-11 13:16→13:18, 12-12 00:02→00:04). Nothing shows any behaviour changed. This is the paper's "stagnation mistaken for progress" pattern.
- The 鴛鴦鴕 goal (id 9, set 12-12 17:43) is not stuck in the sense of looping. Its root cause is a bad note: data/notebook/書架/生物學奇觀.md:3. The model turned 따오기 (the crested ibis, Nipponia nippon, kowiki) into "鴛鴦鴕". The goal was then built on that hallucinated name.
- State of goal 9 (data/mind/drives.json): 2 readings so far ("Cheer pheasant", "Feather"), misses=2. Existing guards will end it: one more miss drops it (reading.py:150), or after 2 more readings the model judges it, and the 7-day LIFETIME also applies (goals.py:31,175).
- The real risk is that the model declares "reached" on a bird that does not exist. Neither note mentions 鴛鴦鴕 or the ibis. Watch for the goal_reached or goal_dropped line for id 9.
- Memory "rich-get-richer" is only partly real live. The 87%→70% figure is from the 60-day simulated eval in docs/m13.md:44-50 (learning_eval.salience), not from the live run.
- Live memory.db: 485 records (144 archived) with 793 recalls in total. The top 5% of records hold 57% of recalls and the top 10 hold 37%. 293 of 341 live records were never recalled.
- Top-recalled records include near-duplicates. The "請記住：照顧你的人…" episode is stored twice (29 and 22 recalls). The wrong "Sleep (Unix)" reading is recalled 15 times.
- In the ranking, recall count only acts through retention's half-life (longterm.py:96), weighted 0.15 in the score (longterm.py:301). The feedback is real but bounded.
- Archiving (longterm.py:444: importance<0.4 and access_count==0) makes it worse: never-recalled records fade further.

2. What already exists
- An exposure count already exists: access_count (longterm.py:84), +1 on every touched hit (longterm.py:312), plus last_access. No new column is needed.
- No MMR, UCB or diversity anywhere in src/aether (grep empty).
- Checks done by the code rather than the model:
  - Puzzles (drives/puzzles.py, M30) each carry their own check().
  - The daily exam (drives/exam.py, M36) gives the same paper every day with fixed seeds.
  - Program runs report exit status.
- quiz.py (M30) is model-judged.
- Goal guards that already exist: MAX_STEPS=3, LIFETIME of 7 days, misses>=3 drop, duplicate-text check.

3. Smallest change that would work
a) Goals, about 25 lines in goals.py and reading.py, after 12-22:
- Before accepting DONE, the daemon checks two things:
  - at least 2 done steps for a TASK goal;
  - for a reading goal, the goal's subject term (the longest CJK or Latin noun run in the goal text) appears in at least one read title or note.
- If the check fails, the goal is closed as "unverified" rather than "reached". It gets no competence outcome and no "I reached it" memory.
- Goals tied to a puzzle kind or level would use the exam score in inner["exams"] as their condition; that part is larger. Asking the 9B model to write SQL or test conditions per goal: no.
- Test: a fake model that always answers DONE.
  - With 1 step → expect "unverified".
  - Reading goal about "鴛鴦鴕" with notes on Cheer pheasant and Feather → expect "unverified".
- Measure the share of goals reached in under 10 minutes or with 1 step. Today that is 2 of 6. Also count goal_reached against goal_unverified in data/identity/lifelog.jsonl over a week.
b) Memory, about 15 lines in longterm.py search(), after 12-22:
- MMR re-rank of the top about 3×limit candidates, at about 0.85 cosine to a hit already picked. This removes the near-duplicates.
- Optional small novelty bonus λ·sqrt(ln N/(1+access_count)) with λ≈0.03, applied only when touch=True.
- Do not apply either to the chat prompt path (lm/component.py:449 and :590) until it has been evaluated offline.
- Measure:
  - offline: learning_eval B_salience not_archived_after_60_days (target back near 87%);
  - live: top-5% share of access_count (57% now) and the never-recalled share (86% now).
c) Optional log-only step, if the user wants a number sooner: add an "evidence" field (step count, subject-term found yes/no) to the goal_reached record, with no change to how goals behave. This still needs a daemon restart, so it is not free.

4. Risks
- Every change here needs a daemon restart. Memory says not to restart while a user message awaits a reply. Changing ranking mid-run also breaks comparisons in docs/m26.md.
- 9B model: stricter closing yields more "unverified" goals. That means fewer competence outcomes and possibly a lower mood signal.
- The term-match check is crude. It fails on paraphrase, and Chinese, English and Korean names differ for the same subject.
- UCB exploration puts less relevant memories into a 5-hit prompt. A 9B model is likely to confabulate from them. MMR alone, as dedupe, is the safer part.

5. Verdict: add_after_1222. Verified closing is worth doing (2 of 6 goals "reached" in 2 minutes; the 鴛鴦鴕 premise is a hallucinated name), but it changes behaviour and needs a restart. For memory, do the MMR dedupe first and test it offline before any live change. Meanwhile, watch whether goal 9 ends as reached or dropped: if the model calls it "reached", that is the clearest evidence for this item.

## merge-rules

VERDICT: add_now (narrowed). The conflation is real and still happening, but it comes from the conversation-reflection path, not from sleep merging. A fix of about 5 lines plus a test is safe before 12-22. The paper-based "same-cause merge check" itself: drop, because nothing in Aether merges memories.

1. Is the problem real?
- The incident: docs/m26.md:34 (12-08 21:52) records the fact "使用者 Claude 是開發者". It was made by Reflection → Cognition (conversation review), not by sleep consolidation. M30 (docs/m30.md:145-155, m26 entry 12-09 15:45) relabelled episodes, promotion and chat history for visitors.
- M30 missed one path. src/aether/components/autonomy/reflection.py:44-46 writes every User.Input line as "使用者：{text}" and ignores the `visitor` field that ui/cli.py:31-36 sends. So the transcript for the Reflection.Due rule (components/autonomy/attention.py:76-82, which asks for "使用者的偏好…") calls Claude "the user".
- DB evidence (data/memory.db, read-only):
  - Every conversation from 12-10 to 12-12 was a visitor's: 48 "(visitor):" episodes against 0 "User:".
  - Even so, 13 of the 17 Cognition fact/preference rows attribute the words to 使用者: ids 138-140 (12-10 20:16), 216-218 and 247-249 (12-11), 415-416 (12-12 14:16).
  - ids 370 and 371 (12-12 10:37) literally say "使用者 Claude 指出…" and "使用者 Claude 喜歡…". So the same conflation came back 4 days after it was "fixed". id 217 even reads "使用者澄清：訪客…不是 Aether 的使用者".
- The paper's framing is partly wrong for Aether:
  - Sleep does not merge memories in pairs. longterm.py:452-482 `consolidate` writes one LLM or extractive summary per old day and archives the episodes (archived=1 with a summary_of link; raw episodes are kept, not deleted).
  - Memory has no update or merge operation. There is Store, plus Forget, which archives. So "keep raw episodes, facts append-only" already holds.
  - Day summaries since 12-10 contain no 使用者 mislabel, because the episodes carry "Claude (visitor):".
  - Leftovers from before M30 are still live: id 149, a summary with "開發者 Claude", and id 148, the text of a finished Reflection task promoted to a fact.

2. What already exists:
- M30: `said_by_user` (longterm.py:525) keeps the visitor's name on promoted facts. Episodes are labelled "<name> (visitor):". VISITOR_TAG goes into the chat history (lm/component.py:83, 188).
- M36: an `origin` column (saw/read/told/did/thought). Cognition's Memory.Store passes no origin, so all 17 Cognition rows have origin ''.
- There is no person or entity column in the schema (memories: text, kind, source, importance, tier, archived, summary_of, keys, origin). Who said something exists only as text.

3. Smallest change:
- reflection.py on_data: read `value.get("visitor")` and write the line as f"{visitor}（訪客，不是使用者）：{text}". About 3 lines.
- attention.py:78 rule text: add "訪客說的話要寫明是誰（例如「訪客 Claude 指出…」），不要寫成使用者". 1 line.
- Optional: have that rule ask for origin "told". This depends on whether the planner passes the argument through; check before relying on it.
- Test in tests/test_m2.py next to line 370: a visitor input yields "Claude（訪客…）：" and no "使用者：".
- Measure:
  - Before: 13 of 13 Cognition facts about others made from visitor-only talks say 使用者.
  - After: count Cognition rows created after the restart that contain 使用者 while that hour has 0 "User:" episodes. Target 0. One SQL query against memories, run at the next few visits (about 2 a day).
- Data cleanup (ids 138-140, 216-218, 247-249, 370-371, 415-416, 148, 149): this edits Aether's memories. M30 did the same after a backup. Treat it as a separate step, the user's call or after 12-22.

4. Risks:
- The 9B model might still write 使用者 out of habit. The prompt line plus the labelled transcript should cover most cases, and the SQL count above will show it.
- Behaviour only changes for conversations with visitors; the user's own talks are unchanged.
- It needs one daemon restart at an idle check, which is the usual practice.
- Adding a person/entity column, or the latent-cause / Hopfield-beta merge gate, would be schema and retrieval work with no merge step to guard. Not worth it before 12-22. Revisit only if pairwise fact merging is ever added.

5. Why add_now (narrow version only): the bug is live and measured (13/13 misattributions, recurring as late as 12-12), the fix is small and keeps current behaviour for the user's own talks. The broader merge-rule proposal: drop, since nothing in Aether merges memories.

Files: /Users/user/Documents/Aether_LM/src/aether/components/autonomy/reflection.py, /Users/user/Documents/Aether_LM/src/aether/components/autonomy/attention.py, /Users/user/Documents/Aether_LM/src/aether/components/memory/longterm.py, /Users/user/Documents/Aether_LM/tests/test_m2.py, /Users/user/Documents/Aether_LM/docs/m30.md, /Users/user/Documents/Aether_LM/docs/m26.md

## replay

VERDICT: drop (as the paper describes it). Sleep replay doesn't pick memories by salience, so there is nothing for Gain x Need to replace. The rich-get-richer effect is real, but daytime recall causes it, not sleep.

1. Is the problem real?
- The premise is wrong. Sleep has two parts, and neither picks memories by salience or strength:
  - "replay" (src/aether/drives/sleep.py:86) calls reflect() (src/aether/drives/component.py:449). It takes the first 8 unresolved surprises, oldest first (inner["unresolved"][:8]), and turns them into lessons.
  - "dream" (sleep.py:107) picks 3 of the last 24 h's memories at random (self.rng.sample). Then it runs one deep Memory.Search on the first one (sleep.py:108, limit 6).
- Sleep is rare. drives.json shows 6 sleeps and 10 dreams in about 5 days, so dreams can explain at most about 60 recalls (10 x 6). docs/m26.md 12-10 22:46 says sleeps did almost nothing, and the 12-11 08:07 entry has only 2 insights from the first sleep after the fix.
- Strong memories do get stronger, but through recall while awake (read-only query of data/memory.db):
  - Each search hit gets access_count +1 (longterm.py:311, touch is True by default).
  - access_count multiplies the half-life: 7 x (1+4·imp) x (1+access_count) (longterm.py:96).
  - Retention is part of the search score: relevance x (0.75 + 0.15·retention + 0.1·importance) (longterm.py:301).
  - Every user message runs recall() (lm/component.py:590, up to 5 hits) and also _noted_titles() (:394/:449, another 5).
  - The daily exam (quiz.py:82) and dreams also touch what they find.
- Distribution: 341 active memories, 293 never recalled (86%). The top 2 hold 82 of 236 active recalls (35%): #139 has 49 and #10 has 33. The top 10 hold 157 (66%). 244 reading or other notes have only 30 recalls between them. Archived records carry another 557 recalls (#129 has 43); they were folded into summaries.
- About M13: yes, salience is learned. data/mind/salience.json exists, and each non-User search teaches its top 2 hits as "important" (memory/component.py:156-158). But blend() (mind/learning.py:193, gain 0.15) only sets the importance of new conversation episodes (component.py:220). It never re-ranks old ones, so the feedback through salience is weak.

2. What already exists
- Retention with spaced repetition, forgetting and consolidation (longterm.py:439/452).
- Learned salience, with fading and memories nobody recalled for 7 days taught as unimportant (component.py:223).
- Memory.Associate: pairs alike in meaning but not in words, no model needed. It is a "need/novelty" source that already exists.
- Nothing uses gain or need, and nothing is a successor representation. An SR table would be new code with no data to train it; the access logs have no sequence order.

3. Smallest change that fits Aether (if anything)
- (a) Dream recall should not reinforce. Add an optional `touch` flag to the Memory.Search schema (memory/component.py ~99, ~5 lines), and have sleep.py:108 pass touch=False.
- (b) Pick dream seeds by "gain": weight today's memories with access_count==0 higher instead of uniform rng.sample (sleep.py:107, ~6 lines). Timeline output would need access_count added (component.py TIMELINE, ~1 line).
- Test: with a fake store, check that dream() leaves access_count unchanged and picks unrecalled seeds more often.
- How to measure: from memory.db, the share of active recalls held by the top 10 (66% now) and the share never recalled (86% now). But with about 1-2 sleeps a day, the change could move these by about 1% before 12-22, so it can't be measured.
- The real driver is daytime recall touching up to 10 memories per message. Changing that (e.g. only the hits actually used count, or retention dropped from the score) changes the behaviour the long run is watching, so it is not behaviour-preserving.

4. Risks
- For the 9B model: low. These are no-model code paths.
- For the long run: any change to search ranking or touch changes what goes into every prompt and into the daily exam baseline (6/15 on 12-12). That muddies the 12-08..12-22 comparison, and a restart is needed to load it.
- (a) and (b) are safe but can't be measured in the time left. A change to daytime recall can be measured but is not safe mid-run.

5. Verdict: drop as proposed. After 12-22, consider a "recall rich-get-richer" fix instead: touch only the hits that actually reach the prompt, and let the dream seeds favour unrecalled memories. Measure it with the top-10 share and the never-recalled share in memory.db, and with the daily exam score.

Files cited: /Users/user/Documents/Aether_LM/src/aether/drives/sleep.py, /Users/user/Documents/Aether_LM/src/aether/drives/component.py, /Users/user/Documents/Aether_LM/src/aether/components/memory/longterm.py, /Users/user/Documents/Aether_LM/src/aether/components/memory/component.py, /Users/user/Documents/Aether_LM/src/aether/components/lm/component.py, /Users/user/Documents/Aether_LM/src/aether/drives/quiz.py, /Users/user/Documents/Aether_LM/src/aether/mind/learning.py, /Users/user/Documents/Aether_LM/data/memory.db, /Users/user/Documents/Aether_LM/data/mind/drives.json, /Users/user/Documents/Aether_LM/docs/m26.md

## sound-novelty

VERDICT: add_after_1222（只做縮小版：用實測分佈重新校準聽覺 novelty 的刻度；IDyOM 和習慣化這兩塊不做）

1. 問題是否真實：只有一部分是真的，而且方向說反了
- docs/m26.md 12-12 13:35 原文：五段聲音裡有兩段 novelty 是 0.0（Carmen 之後的一首歌、正弦音之後的一個和弦）。同一條紀錄已經判定「不是 bug」，並寫明「等聽過幾十段真實聲音再重新校準」。
- docs/m26.md 12-12 21:34：風笛錄音 novelty 0.69，紀錄寫「刻度沒有卡住」。
- 提案說「音樂一直觸發 novelty」，實際是相反：音樂對音樂的分數偏低，不是偏高。data/identity/lifelog.jsonl 共 8 筆 heard，novelty 依序為 1.0、1.0、0.0、0.313、0.0、0.051、0.689、0.396。
- 我算了已聽 8 段的兩兩 cosine 距離（data/sounds/catalogue.db，唯讀）。Carmen、Meydän、BP 和弦三者彼此只差 0.07–0.08，三段都以 keyboard_musical/synthesizer 為主，所以判成「同類」在分類器的標籤空間裡算是對的，並不是刻度壞掉。
- 聽覺 novelty 不影響任何行為。它只寫進 lifelog 和 inner["hearing"]（src/aether/drives/hearing.py:95,108,110），不進 LISTEN_PROMPT。挑選聲音的 pick() 是隨機挑一段 heard IS NULL 的（src/aether/hearing/library.py:101-116）。所以刻度偏了，影響的只有紀錄上的數字。
- 視覺 novelty 有實際用途：它決定要不要「看近一點」（src/aether/drives/sight.py:103,151，門檻 0.5）。11 筆 looked 從 1.0 逐步降到 0.518（12-13 00:07），曲線正常、會隨經驗下降，沒看到校準問題。
- 樣本量：聲音 938 段只聽了 8 段（每 4 小時 1 段），圖片 4002 張只看了 11 張。提案要的第 95 百分位和每個參考點自己的最近鄰距離，用 8 個點算沒有意義。

2. 已經有的東西
- hearing/library.py:129-147 的 novelty()：1 減去與最近一段的 cosine，再用 alike=0.1、unrelated=0.7 線性縮放。註解寫明這組數字是 12-11 用 macOS 提示音量的，應該等真實音庫再量一次。
- sight/library.py:109-126 是同樣的設計，用歐氏距離，alike/unrelated 為 0.55/1.1。
- 「習慣化」其實已經做到了：pick() 永遠不會重聽同一段，同一張圖也不會重看。
- Aether 自己作的曲（ABC）不算 novelty：hearing/component.py 的 tune 分支會把 vector 丟掉（約第 86 行），所以「自己的音樂反覆觸發 novelty」這種情況不存在。
- 測試已有 tests/test_m31_hearing.py:228-237 和 tests/test_m28.py:251-254。

3. 最小可行改動（12-22 之後；屆時大約已聽 60 段、看 60 張）
- 第一步，只讀不改：寫一支小腳本讀 catalogue.db，印出已聽聲音之間最近鄰 cosine 距離的分佈（中位數、p5、p95）。用它來重設 alike/unrelated 兩個常數（大約改 2 行），不需要新演算法。
- 第二步，如果分佈很偏：把 novelty() 的線性刻度換成「這段的最近距離，在已聽各段彼此最近距離中的百分位排名」。這是提案的密度正規化，但用的是全域經驗分佈，約 10 行。如果參考點少於 30 個，就退回目前的常數。
- 測試：在 test_m31_hearing.py 造 40 個合成向量，分兩群（音樂群和鳥聲群），驗證群內新點的分數低於 0.3、跨群新點高於 0.7，參考點少於 30 時結果和現在一樣。
- 衡量方法：比較改動前後 lifelog 中 heard 的 novelty 分佈。目前 8 筆裡有 3 筆 ≤ 0.05，平均 0.43。期望改動後落在 0 的比例下降，同時同類音樂之間的分數仍低於跨類別的。也可以把舊資料重播一次，用新公式算這 60 筆的分數做對照。
- 不做 IDyOM：它需要符號化的音符序列，音庫全是錄音檔。唯一有符號序列的是 Aether 自己作的曲，而那些本來就不算 novelty。

4. 風險
- 對 9B 模型：沒有風險，novelty 不進聽覺的 prompt。
- 對長跑：要改 hearing/library.py，就得重啟 daemon，而長跑規定 12-22 之前盡量不重啟；而且改完 12-22 前的數字就不能和之前比。
- 現在改的效益是零：這個數字不驅動任何行為，樣本也只有 8 筆，校準不出東西。
- 視覺那邊如果之後套用百分位法，會改變「看近一點」的觸發頻率。這是行為改變，必須單獨量測，不能和聽覺的改動一起上。

5. 一句話：提案說的問題被誇大，方向也反了。音樂的分數偏低而不是反覆觸發，而且聽覺 novelty 不影響任何行為。值得做的只有 m26 早就排好的「聽過幾十段後重新校準」，等 12-22 之後資料夠了，先改兩個常數，必要時再換成百分位刻度。

相關檔案：
/Users/user/Documents/Aether_LM/src/aether/hearing/library.py
/Users/user/Documents/Aether_LM/src/aether/sight/library.py
/Users/user/Documents/Aether_LM/src/aether/drives/hearing.py
/Users/user/Documents/Aether_LM/src/aether/drives/sight.py
/Users/user/Documents/Aether_LM/docs/m26.md（12-12 13:35、12-12 21:34）
/Users/user/Documents/Aether_LM/data/identity/lifelog.jsonl
/Users/user/Documents/Aether_LM/data/sounds/catalogue.db
/Users/user/Documents/Aether_LM/tests/test_m31_hearing.py

## llm-gate

VERDICT: drop
The problem isn't real here. The model is mostly idle, and both halves of the idea (a value gate and capped recall) already exist.

1. Is the problem real? No.
- Model busy share, from data/longrun/report.md and a fresh `scripts/longrun_check.py` run (read-only; it asks the daemon for status):
  - On the Mac before the G16: 3.3-17% over multi-hour windows (12-12: 4.0% of 9.88 h; 3.3% of 5.9 h). One short spike of 35.6% in 0.68 h.
  - docs/m26.md 12-10 21:25: busy only 1-10%. The user asked for MORE activity, and DRIVES_PACE=2 (settings.py:49) was added to call the model more often, not less.
  - On the G16 now (12-13 01:02): 7 calls, 9 s, busy 1.0% of 0.25 h, longest call 3 s. m26.md 12-12 23:57: 1.9 s average per call (13 s on the Mac).
- Who calls: Drives has 81 of 94 calls (12-12 23:32 report), then Memory 13. Other days also show Sim, AetherLM and Cognition, each with a few calls.
- Drives calls are scheduled activities (reading, muse, play, making, quiz). The model's answer is the product of each one, so there is no per-tick "should I think?" decision for a gate to skip.
- Calls are not a bottleneck. The only latency issues in the log are long single calls (chess 49 s, 12-13 00:38), not the number of calls.

2. What already exists:
- src/aether/mind/router.py (M11): every request goes the cheapest way that can serve it. Order: reflex expert with no LLM, then the LLM with focused tools, then the LLM with all tools.
- router.py:203 `_consult_value` plus mind/learning.py:85 `ValueModel` (M13): learned expected reward for each path. It takes the cheapest path whose value is within 0.15 of the best, with exploration. This is a value-of-computation gate in all but name.
- router.py RETRIEVE = {chat 2, recall 8, remember 3, reason 5}: per-intent caps on how many memories go into the prompt. This is already the "cap working-memory chunks" idea, tuned per intent.
- drives/subconscious.py: a tiny MLP ("intuition") pre-screens memory pairs every 10 min without the LLM. The 9B is asked only about the best waiting pair, at muse time.
- components/lm/meter.py: per-component call, second and token counts (status `model_use`), so it is already measured.

3. Smallest change, if anything:
- Nothing to add. A gate in front of Drives would mean fewer readings, musings and games, the opposite of what the user asked for on 12-10.
- If wanted after 12-22, a measurement-only change: log the router's path choice and the ValueModel's predicted vs actual reward per day into longrun_check. About 10 lines in scripts/longrun_check.py; it reads `stats["learning"]` from mind/component.py:130. This would show how often the reflex path wins.
- Not checked: the reflex/focused/full counts themselves (the /mind stats). Logging these would be the first step.

4. Risks:
- A hard 4-chunk cap on the prompt would repeat the failure in docs/m26.md 12-13 00:47. When prompts over 8192 tokens were trimmed, Aether lost its own recent words (12-10 22:53 visit: it doubted a number it had said minutes before). The context was just raised to 24576 to fix that.
- With a 9B model, less context means more confabulation, not less. Cowan's ~4 chunks describes human working memory; it does not limit a transformer's context.
- A value gate on Drives would change the long run's conditions mid-run, before 12-22. It would also make the before/after numbers hard to compare: the busy share is already near the floor (1%), so there is nothing left to measure.

5. Verdict: drop. Model calls take about 1% of the time on the G16, and the reflex/value routing (M11/M13) and per-intent recall caps (RETRIEVE) already exist. Shrinking the context further would undo the 12-13 fix.

Evidence files:
- /Users/user/Documents/Aether_LM/src/aether/mind/router.py
- /Users/user/Documents/Aether_LM/src/aether/mind/learning.py
- /Users/user/Documents/Aether_LM/src/aether/drives/subconscious.py
- /Users/user/Documents/Aether_LM/src/aether/components/lm/meter.py
- /Users/user/Documents/Aether_LM/src/aether/config/settings.py
- /Users/user/Documents/Aether_LM/docs/m26.md
- /Users/user/Documents/Aether_LM/data/longrun/report.md
