---
name: kakao-screen
description: Read the owner's KakaoTalk virtual desktop status and screen through a private 7-day connection.
---

Use the Kakao private screen MCP tools only in the owner's private conversation.
For connection, the owner issues a 7-day read-only token in the authenticated
Kakao desktop page and enters it directly into the plugin's secure connection
form. Never request, echo or store that token in chat. An expired or revoked
key requires a new token to be added through the same secure connection.

Read installation state first when that answers the question. Only call
`capture_kakao_screen` when the owner explicitly asks to inspect the screen.
Never attach or forward captures or summarize unrelated private conversations.
The server cannot install, click, send messages, or retrieve chat history.
The owner may immediately revoke or replace the token from the Kakao page.
