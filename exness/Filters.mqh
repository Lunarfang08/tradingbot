//+------------------------------------------------------------------+
//| Filters.mqh — spread / session / news placeholders                 |
//+------------------------------------------------------------------+
#ifndef RAFLAY_FILTERS_MQH
#define RAFLAY_FILTERS_MQH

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

bool Filters_NewsPause(int pause_minutes)
{
   // Placeholder: full news calendar needs external CSV/WebRequest feed.
   // Returns false (do not pause) until calendar is wired.
   return false;
}

#endif
