//+------------------------------------------------------------------+
//| Risk.mqh                                                           |
//+------------------------------------------------------------------+
#ifndef RAFLAY_RISK_MQH
#define RAFLAY_RISK_MQH

bool Risk_DemoTradingAllowed()
{
   return AccountInfoInteger(ACCOUNT_TRADE_MODE) == ACCOUNT_TRADE_MODE_DEMO
          && TerminalInfoInteger(TERMINAL_CONNECTED)
          && TerminalInfoInteger(TERMINAL_TRADE_ALLOWED)
          && MQLInfoInteger(MQL_TRADE_ALLOWED)
          && AccountInfoInteger(ACCOUNT_TRADE_ALLOWED)
          && AccountInfoInteger(ACCOUNT_TRADE_EXPERT);
}

// Shared kill switch: Python writes raflay_emergency.stop into MQL5/Files (local or COMMON).
bool Risk_EmergencyStopActive()
{
   string fname = "raflay_emergency.stop";
   if(FileIsExist(fname) || FileIsExist(fname, FILE_COMMON))
      return true;
   if(GlobalVariableCheck("RaflayEmergencyStop") && GlobalVariableGet("RaflayEmergencyStop") > 0.5)
      return true;
   return false;
}

void Risk_CloseAllMagic(long magic)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != magic) continue;
      string sym = PositionGetString(POSITION_SYMBOL);
      long type = PositionGetInteger(POSITION_TYPE);
      MqlTradeRequest req; MqlTradeResult res; ZeroMemory(req); ZeroMemory(res);
      req.action = TRADE_ACTION_DEAL;
      req.position = ticket;
      req.symbol = sym;
      req.volume = PositionGetDouble(POSITION_VOLUME);
      req.type = (type == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      req.price = (type == POSITION_TYPE_BUY) ? SymbolInfoDouble(sym, SYMBOL_BID)
                                              : SymbolInfoDouble(sym, SYMBOL_ASK);
      req.deviation = 30;
      req.magic = magic;
      if(Risk_SendMarket(req, res))
         Print("Exness emergency close ticket=", ticket, " deal=", res.deal);
   }
}

bool Risk_SendMarket(MqlTradeRequest &req, MqlTradeResult &res)
{
   long filling = SymbolInfoInteger(req.symbol, SYMBOL_FILLING_MODE);
   long execution = SymbolInfoInteger(req.symbol, SYMBOL_TRADE_EXEMODE);
   if(execution == SYMBOL_TRADE_EXECUTION_INSTANT || execution == SYMBOL_TRADE_EXECUTION_REQUEST
      || (filling & SYMBOL_FILLING_FOK) != 0)
      req.type_filling = ORDER_FILLING_FOK;
   else if((filling & SYMBOL_FILLING_IOC) != 0)
      req.type_filling = ORDER_FILLING_IOC;
   else if(execution == SYMBOL_TRADE_EXECUTION_MARKET)
   {
      Print("Exness order skipped: no supported market fill policy for ", req.symbol);
      return false;
   }
   else
      req.type_filling = ORDER_FILLING_RETURN;

   ResetLastError();
   if(OrderSend(req, res) && res.deal != 0
      && (res.retcode == TRADE_RETCODE_DONE || res.retcode == TRADE_RETCODE_DONE_PARTIAL))
      return true;
   Print("Exness order fill unconfirmed ", req.symbol, " retcode=", res.retcode,
         " order=", res.order, " error=", GetLastError(), " ", res.comment);
   return false;
}

int Risk_CountOpenTotal(long magic)
{
   int count = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) == magic)
         count++;
   }
   return count;
}

int Risk_CountOpen(long magic)
{
   int count = 0;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) == magic && PositionGetString(POSITION_SYMBOL) == _Symbol)
         count++;
   }
   return count;
}

bool Risk_AllowNewTrade(long magic, int max_open, double daily_loss_pct, double max_dd_pct, int max_consec)
{
   if(Risk_CountOpen(magic) >= max_open)
      return false;
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double balance = AccountInfoDouble(ACCOUNT_BALANCE);
   if(balance <= 0) return false;
   if(max_dd_pct > 0)
   {
      double dd = (balance - equity) / balance * 100.0;
      if(dd >= max_dd_pct)
         return false;
   }
   // Daily loss cap disabled when daily_loss_pct <= 0 (no next-day lockout).
   static double day_start_equity = 0;
   static int day = -1;
   MqlDateTime dt;
   TimeToStruct(TimeCurrent(), dt);
   if(day != dt.day)
   {
      day = dt.day;
      day_start_equity = equity;
   }
   if(daily_loss_pct > 0 && day_start_equity > 0)
   {
      double day_loss = (day_start_equity - equity) / day_start_equity * 100.0;
      if(day_loss >= daily_loss_pct)
         return false;
   }
   // Consecutive losses are tracked, but they must not block the next trade.
   return true;
}

double Risk_LotFromPercent(double risk_pct, double sl_distance)
{
   double equity = AccountInfoDouble(ACCOUNT_EQUITY);
   double risk_money = equity * risk_pct;
   double tick_value = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_VALUE_LOSS);
   double tick_size  = SymbolInfoDouble(_Symbol, SYMBOL_TRADE_TICK_SIZE);
   if(tick_size <= 0 || sl_distance <= 0 || tick_value <= 0)
      return 0;
   double loss_per_lot = (sl_distance / tick_size) * tick_value;
   if(loss_per_lot <= 0) return 0;
   double lot = risk_money / loss_per_lot;
   double step = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_STEP);
   double vmin = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MIN);
   double vmax = SymbolInfoDouble(_Symbol, SYMBOL_VOLUME_MAX);
   if(step <= 0 || vmin <= 0 || vmax < vmin)
      return 0;
   lot = NormalizeDouble(MathFloor(MathMin(lot, vmax) / step) * step, 8);
   return lot >= vmin ? lot : 0;
}

bool Risk_ClosedPositionProfit(ulong position_id, long magic, ENUM_DEAL_TYPE direction, double &net)
{
   if(!HistorySelectByPosition(position_id))
      return false;
   double opened = 0, closed = 0;
   net = 0;
   for(int i = 0; i < HistoryDealsTotal(); i++)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0)
         return false;
      net += HistoryDealGetDouble(ticket, DEAL_PROFIT) + HistoryDealGetDouble(ticket, DEAL_SWAP)
             + HistoryDealGetDouble(ticket, DEAL_COMMISSION) + HistoryDealGetDouble(ticket, DEAL_FEE);
      long type = HistoryDealGetInteger(ticket, DEAL_TYPE);
      if(type != DEAL_TYPE_BUY && type != DEAL_TYPE_SELL)
         continue;
      if(HistoryDealGetInteger(ticket, DEAL_MAGIC) != magic)
         return false;
      long entry = HistoryDealGetInteger(ticket, DEAL_ENTRY);
      double volume = HistoryDealGetDouble(ticket, DEAL_VOLUME);
      if(entry == DEAL_ENTRY_IN && type == direction)
         opened += volume;
      else if(entry == DEAL_ENTRY_OUT && type != direction)
         closed += volume;
      else
         return false;
   }
   return opened > 0 && MathAbs(opened - closed) < 1e-8 && MathIsValidNumber(net);
}

bool Risk_ProfitSupported(long magic, int signal, double minimum_percent)
{
   datetime now = TimeCurrent();
   if(!HistorySelect(now - 30 * 86400, now))
      return false;
   ENUM_DEAL_TYPE direction = signal > 0 ? DEAL_TYPE_BUY : DEAL_TYPE_SELL;
   ulong positions[];
   for(int i = HistoryDealsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0 || HistoryDealGetInteger(ticket, DEAL_MAGIC) != magic
         || HistoryDealGetString(ticket, DEAL_SYMBOL) != _Symbol
         || HistoryDealGetInteger(ticket, DEAL_ENTRY) != DEAL_ENTRY_OUT
         || HistoryDealGetInteger(ticket, DEAL_TYPE) == direction)
         continue;
      ulong id = (ulong)HistoryDealGetInteger(ticket, DEAL_POSITION_ID);
      bool seen = false;
      for(int j = 0; j < ArraySize(positions); j++)
         if(positions[j] == id) { seen = true; break; }
      if(seen || id == 0)
         continue;
      int size = ArraySize(positions);
      if(ArrayResize(positions, size + 1, 30) != size + 1)
         return false;
      positions[size] = id;
   }

   int samples = 0, wins = 0;
   double total = 0;
   for(int i = 0; i < ArraySize(positions) && samples < 30; i++)
   {
      double net = 0;
      if(!Risk_ClosedPositionProfit(positions[i], magic, direction, net))
         continue;
      samples++;
      if(net > 0) wins++;
      total += net;
   }
   if(samples < 20)
   {
      Print("Exness profit gate: insufficient settled positions ", _Symbol, " ", EnumToString(direction),
            " samples=", samples, "/20");
      return false;
   }
   // Same one-sided 95% Wilson bound as the continuous demo desks.
   const double z = 1.645;
   double rate = (double)wins / samples;
   double adjustment = z * z / samples;
   double lower = (rate + adjustment / 2 - z * MathSqrt((rate * (1 - rate) + adjustment / 4) / samples))
                  / (1 + adjustment);
   bool allowed = lower * 100 >= minimum_percent && total > 0;
   if(!allowed)
      Print("Exness profit gate: ", _Symbol, " ", EnumToString(direction), " samples=", samples,
            " lower bound=", DoubleToString(lower * 100, 2), "% minimum=", minimum_percent, "% net=", total);
   return allowed;
}

void Risk_CloseOpposite(long magic, int signal)
{
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != magic) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      long type = PositionGetInteger(POSITION_TYPE);
      bool close = (signal > 0 && type == POSITION_TYPE_SELL) || (signal < 0 && type == POSITION_TYPE_BUY);
      if(!close) continue;
      MqlTradeRequest req; MqlTradeResult res; ZeroMemory(req); ZeroMemory(res);
      req.action = TRADE_ACTION_DEAL;
      req.position = ticket;
      req.symbol = _Symbol;
      req.volume = PositionGetDouble(POSITION_VOLUME);
      req.type = (type == POSITION_TYPE_BUY) ? ORDER_TYPE_SELL : ORDER_TYPE_BUY;
      req.price = (type == POSITION_TYPE_BUY) ? SymbolInfoDouble(_Symbol, SYMBOL_BID)
                                              : SymbolInfoDouble(_Symbol, SYMBOL_ASK);
      req.deviation = 20;
      req.magic = magic;
      Risk_SendMarket(req, res);
   }
}

void Risk_UpdateConsecLosses(long magic)
{
   // Count most recent closed deals for this magic; update RaflayConsecLoss GV.
   // Uses history of today.
   datetime from = TimeCurrent() - 7 * 24 * 3600;
   if(!HistorySelect(from, TimeCurrent()))
      return;
   int consec = 0;
   int total = HistoryDealsTotal();
   for(int i = total - 1; i >= 0; i--)
   {
      ulong ticket = HistoryDealGetTicket(i);
      if(ticket == 0) continue;
      if(HistoryDealGetInteger(ticket, DEAL_MAGIC) != magic) continue;
      long entry = HistoryDealGetInteger(ticket, DEAL_ENTRY);
      if(entry != DEAL_ENTRY_OUT && entry != DEAL_ENTRY_OUT_BY)
         continue;
      double profit = HistoryDealGetDouble(ticket, DEAL_PROFIT)
                    + HistoryDealGetDouble(ticket, DEAL_SWAP)
                    + HistoryDealGetDouble(ticket, DEAL_COMMISSION);
      if(profit < 0)
         consec++;
      else if(profit > 0)
         break;
   }
   GlobalVariableSet("RaflayConsecLoss", (double)consec);
}

void Risk_TrailOpen(long magic, double atr_mult)
{
   double atr = 0;
   int h = iATR(_Symbol, PERIOD_M15, 14);
   double buf[];
   if(h != INVALID_HANDLE && CopyBuffer(h, 0, 0, 1, buf) > 0)
      atr = buf[0] * atr_mult;
   if(atr <= 0) return;
   for(int i = PositionsTotal() - 1; i >= 0; i--)
   {
      ulong ticket = PositionGetTicket(i);
      if(ticket == 0) continue;
      if(PositionGetInteger(POSITION_MAGIC) != magic) continue;
      if(PositionGetString(POSITION_SYMBOL) != _Symbol) continue;
      long type = PositionGetInteger(POSITION_TYPE);
      double price = PositionGetDouble(POSITION_PRICE_OPEN);
      double sl = PositionGetDouble(POSITION_SL);
      double new_sl = sl;
      if(type == POSITION_TYPE_BUY)
      {
         double bid = SymbolInfoDouble(_Symbol, SYMBOL_BID);
         new_sl = MathMax(sl, bid - atr);
      }
      else
      {
         double ask = SymbolInfoDouble(_Symbol, SYMBOL_ASK);
         new_sl = (sl == 0) ? ask + atr : MathMin(sl, ask + atr);
      }
      if(new_sl == sl) continue;
      MqlTradeRequest req; MqlTradeResult res; ZeroMemory(req); ZeroMemory(res);
      req.action = TRADE_ACTION_SLTP;
      req.position = ticket;
      req.symbol = _Symbol;
      req.sl = new_sl;
      req.tp = PositionGetDouble(POSITION_TP);
      if(!OrderSend(req, res) || res.retcode != TRADE_RETCODE_DONE)
         Print("Exness trailing stop update failed for ticket ", ticket, " retcode=", res.retcode);
   }
}

#endif
