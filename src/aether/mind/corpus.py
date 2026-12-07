"""Seed examples for the intent module (M11): Chinese and English.

Each intent maps to a capability group (router.GROUPS). The module starts
from these and keeps learning from what the LLM actually does (router.observe).
The evaluation corpus (evals/cognition_eval.py) uses different phrasings.
"""

SEED: dict[str, list[str]] = {
    "chat": [
        "hi", "hello there", "good morning", "how are you", "thanks!", "thank you so much",
        "tell me a joke", "what do you think about rainy days", "explain what a black hole is",
        "why is the sky blue", "write a short poem about autumn", "translate 'good night' into French",
        "what is the capital of Japan", "summarise the idea of entropy in two sentences",
        "你好", "早安", "謝謝你", "你今天好嗎", "講個笑話", "解釋一下什麼是量子糾纏",
        "天空為什麼是藍色的", "幫我寫一首關於秋天的短詩", "把「晚安」翻成英文", "日本的首都是哪裡",
        "你覺得人工智慧會有意識嗎", "用兩句話說明熵是什麼", "晚安", "你是誰",
    ],
    "recall": [
        "what do you remember about my project", "do you remember what I told you yesterday",
        "what did I say about the meeting", "what do you know about me", "recall my notes about python",
        "have I mentioned my sister before", "what was the name of the restaurant I liked",
        "你記得我的專案嗎", "我之前跟你說過什麼", "你還記得我喜歡的餐廳嗎", "你知道我哪些事",
        "我上次說的會議是什麼時候", "回想一下我們聊過的旅行計畫", "我有跟你提過我妹妹嗎",
    ],
    "remember": [
        "remember that my birthday is in May", "please remember I prefer tea over coffee",
        "note that the meeting moved to Friday", "keep in mind that I'm allergic to peanuts",
        "remember: the wifi password is on the fridge", "save this to memory: dentist on Monday",
        "記住我的生日是五月", "請記得我比較喜歡喝茶", "記下來：會議改到星期五", "幫我記住我對花生過敏",
        "記住這件事：週一要看牙醫", "你要記得我住在台北",
    ],
    "files": [
        "list the files", "what files are in the workspace", "show me notes.txt", "read todo.md",
        "open report.txt", "create a file called ideas.txt with three ideas", "write hello to greeting.txt",
        "delete old.txt", "append a line to shopping.txt", "rename draft.txt", "what's in plan.md",
        "look at photo.png and tell me what's in it", "transcribe memo.wav",
        "列出檔案", "工作區有哪些檔案", "打開 notes.txt", "讀一下 todo.md", "幫我建立 ideas.txt 寫三個點子",
        "刪掉 old.txt", "在 shopping.txt 加一行牛奶", "plan.md 裡面寫了什麼", "看看 photo.png 裡有什麼",
        "把 memo.wav 轉成文字", "新增一個檔案叫 diary.txt",
    ],
    "screen": [
        "what's on the screen", "click the Files tab", "type hello in the editor", "press ctrl+s",
        "save the document in the editor", "move the mouse to the save button", "what changed on screen",
        "switch to the mail tab", "click on OK", "describe the desktop",
        "螢幕上有什麼", "點一下 Files 分頁", "在編輯器輸入你好", "按 ctrl+s 存檔", "切到郵件分頁",
        "畫面剛剛變了什麼", "把滑鼠移到存檔按鈕", "按確定", "描述一下桌面",
    ],
    "web": [
        "fetch https://example.com", "open the page at www.python.org", "what does https://news.site/a say",
        "read this url https://docs.python.org/3/", "download the page example.org and summarise it",
        "幫我抓 https://example.com 的內容", "這個網址在說什麼 https://news.site/a",
        "打開網頁 www.python.org", "讀一下 https://docs.python.org/3/ 給我摘要",
    ],
    "system": [
        "how is the habitat doing", "vm status", "take a snapshot of the world", "restore the last snapshot",
        "what tasks are running", "show the task list", "how much did perception need the llm",
        "network status", "list snapshots",
        "habitat 狀態如何", "虛擬機狀態", "幫世界做一個快照", "還原上一個快照", "現在有哪些任務",
        "列出任務", "網路狀態", "感知用了多少次 LLM",
    ],
    "time": [
        "what time is it", "what's the date today", "what day is it", "current time please",
        "現在幾點", "今天幾號", "今天星期幾", "現在時間",
    ],
    "reason": [
        "plan a three day trip to Kyoto and save it to trip.md", "compare my notes with the screen and fix mistakes",
        "find the bug in calc.py and fix it", "check the web page and remember the key points",
        "organise all my text files into a summary", "read the mail and do what it asks",
        "幫我規劃三天京都行程並存成 trip.md", "找出 calc.py 的錯誤並修好", "把所有文字檔整理成一份摘要",
        "看網頁然後把重點記下來", "讀信然後照信上說的做",
    ],
}
