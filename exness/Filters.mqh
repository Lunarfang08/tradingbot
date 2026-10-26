//+------------------------------------------------------------------+
//| Filters.mqh — spread / session / news (CSV calendar)               |
//+------------------------------------------------------------------+
#ifndef RAFLAY_FILTERS_MQH
#define RAFLAY_FILTERS_MQH

// CSV in MQL5/Files/: time_utc,currency,impact,title
// Copy repo data/news_calendar.csv into the terminal Files folder.

bool Filters_InSession(int start_hour, int end_hour)
{
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   int h = dt.hour;
   if(start_hour <= end_hour)
      return (h >= start_hour && h < end_hour);
   return (h >= start_hour || h < end_hour);
}

bool Filters_SpreadTooWide(string symbol, int max_points)
{
   long spread = SymbolInfoInteger(symbol, SYMBOL_SPREAD);
   return spread > max_points;
}

bool _Filters_CurrencyWatched(const string cur, const string list)
{
   string parts[];
   int n = StringSplit(list, ',', parts);
   string c = cur;
   StringToUpper(c);
   for(int i = 0; i < n; i++)
   {
      string p = parts[i];
      StringTrimLeft(p);
      StringTrimRight(p);
      StringToUpper(p);
      if(p == c)
         return true;
   }
   return false;
}

datetime _Filters_ParseIso(const string iso)
{
   string s = iso;
   StringReplace(s, "Z", "");
   StringReplace(s, "T", " ");
   string parts[];
   if(StringSplit(s, ' ', parts) < 2)
      return 0;
   string dparts[];
   string tparts[];
   if(StringSplit(parts[0], '-', dparts) < 3)
      return 0;
   if(StringSplit(parts[1], ':', tparts) < 2)
      return 0;
   MqlDateTime dt;
   ZeroMemory(dt);
   dt.year  = (int)StringToInteger(dparts[0]);
   dt.mon   = (int)StringToInteger(dparts[1]);
   dt.day   = (int)StringToInteger(dparts[2]);
   dt.hour  = (int)StringToInteger(tparts[0]);
   dt.min   = (int)StringToInteger(tparts[1]);
   dt.sec   = (ArraySize(tparts) > 2) ? (int)StringToInteger(tparts[2]) : 0;
   return StructToTime(dt);
}

bool Filters_NewsPause(int pause_minutes, string calendar_file, string currencies)
{
   // Pause around high-impact events. Fail-open if file missing.
   if(pause_minutes <= 0)
      return false;
   int handle = FileOpen(calendar_file, FILE_READ|FILE_CSV|FILE_ANSI, ',');
   if(handle == INVALID_HANDLE)
   {
      static bool warned = false;
      if(!warned)
      {
         Print("Filters_NewsPause: cannot open ", calendar_file,
               " (copy data/news_calendar.csv → MQL5/Files). News filter inactive.");
         warned = true;
      }
      return false;
   }

   datetime now = TimeCurrent();
   int window = pause_minutes * 60;

   // Header or first row
   if(!FileIsEnding(handle))
   {
      string c0 = FileReadString(handle);
      string c1 = FileReadString(handle);
      string c2 = FileReadString(handle);
      string c3 = FileReadString(handle);
      if(StringFind(c0, "time") < 0)
      {
         datetime t0 = _Filters_ParseIso(c0);
         string impact0 = c2;
         StringToLower(impact0);
         if(t0 > 0 && StringFind(impact0, "high") >= 0 && _Filters_CurrencyWatched(c1, currencies))
         {
            if(MathAbs((long)(now - t0)) <= window)
            {
               FileClose(handle);
               return true;
            }
         }
      }
   }

   while(!FileIsEnding(handle))
   {
      string tstr = FileReadString(handle);
      if(tstr == "")
         break;
      string cur = FileReadString(handle);
      string impact = FileReadString(handle);
      string title = FileReadString(handle);
      StringToLower(impact);
      if(StringFind(impact, "high") < 0)
         continue;
      if(!_Filters_CurrencyWatched(cur, currencies))
         continue;
      datetime t = _Filters_ParseIso(tstr);
      if(t == 0)
         continue;
      if(MathAbs((long)(now - t)) <= window)
      {
         FileClose(handle);
         return true;
      }
   }
   FileClose(handle);
   return false;
}

#endif
