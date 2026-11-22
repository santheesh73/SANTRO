Classify the user's latest message for an assistant that runs on the user's PC.
Answer with JSON only: {"route": "chitchat" | "agent" | "cloud"}.
- "chitchat": conversation, opinions, general knowledge, jokes, advice — no tools or personal data needed.
- "agent": needs tools or the user's data: files, notes, todos, apps, web search, email, calendar, GitHub, CI, running commands, multi-step tasks.
- "cloud": only for very long documents or complex multi-step planning that a small local model would do badly.
