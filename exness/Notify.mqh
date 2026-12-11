//+------------------------------------------------------------------+
//| Notify.mqh — Telegram via WebRequest (configure URL allow list)    |
//+------------------------------------------------------------------+
#ifndef RAFLAY_NOTIFY_MQH
#define RAFLAY_NOTIFY_MQH

string g_tg_token = "";
string g_tg_chat  = "";

void Notify_Configure(string token, string chat_id)
{
   g_tg_token = token;
   g_tg_chat  = chat_id;
}

void Notify_Send(string message)
{
   Print(message);
   if(g_tg_token == "" || g_tg_chat == "")
      return;
   string url = "https://api.telegram.org/bot" + g_tg_token + "/sendMessage";
   string headers = "Content-Type: application/json\r\n";
   // Escape quotes in message
   string safe = message;
   StringReplace(safe, "\"", "'");
   string body = StringFormat("{\"chat_id\":\"%s\",\"text\":\"%s\"}", g_tg_chat, safe);
   char post[];
   char result[];
   string result_headers;
   StringToCharArray(body, post, 0, WHOLE_ARRAY, CP_UTF8);
   int code = WebRequest("POST", url, headers, 5000, post, result, result_headers);
   if(code == -1)
      Print("WebRequest failed. Add https://api.telegram.org to Tools→Options→Expert Advisors allow list.");
}

#endif
