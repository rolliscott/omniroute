import MetaTrader5 as mt5
import pandas as pd
import numpy as np
import time
import json
import os
from datetime import datetime, timedelta

class Logger:
def init(self, filename):
self.filename = filename
def log(self, msg):
timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
line = f"[{timestamp}] {msg}"
print(line)
with open(self.filename, "a") as f:
f.write(line + "\n")

class ATR8CircleBot:
def init(self, config):
self.cfg = config
self.symbol = config['symbol']
self.risk_percent = config['risk_percent']
self.magic = config['magic_number']
self.station = 0
self.volcano_bias = "NEUTRAL"
self.equilibrium_box = {}
self.s2_sl_intel = 0
self.arm_s3_flip = False
self.entry_price_s2 = 0
self.logger = Logger(config['log_file'])

def safe_mt5(self, func, *args):
# AUTO-RESTART WRAPPER
for i in range(3):
try:
if not mt5.terminal_info():
self.logger.log("MT5 Disconnected. Re-initializing...")
mt5.initialize()
time.sleep(5)
return func(*args)
except Exception as e:
self.logger.log(f"MT5 Error: {e}. Retry {i+1}/3")
time.sleep(10)
return None

def get_rates(self, timeframe, bars=300):
return self.safe_mt5(mt5.copy_rates_from_pos, self.symbol, timeframe, 0, bars)

def get_atr(self, df, period=14):
if df is None or len(df) < period: return 0
df = pd.DataFrame(df)
high, low, close = df['high'], df['low'], df['close']
tr = np.maximum(high - low, np.maximum(abs(high - close.shift(1)), abs(low - close.shift(1))))
return tr.rolling(period).mean().iloc[-1]

def get_ema(self, df, period):
df = pd.DataFrame(df)
return df['close'].ewm(span=period, adjust=False).mean()

# ===== EYE 1: VOLCANO RIDER 30M =====
def update_volcano_bias(self):
df_30m = self.get_rates(mt5.TIMEFRAME_M30)
if df_30m is None or len(df_30m) < 200: return "NEUTRAL"

ema20 = self.get_ema(df_30m, 20).iloc[-1]
sma100 = pd.DataFrame(df_30m)['close'].rolling(100).mean().iloc[-1]
close = df_30m['close'].iloc[-1]

if close > ema20 > sma100: self.volcano_bias = "BULL_REGIME"
elif close < ema20 < sma100: self.volcano_bias = "BEAR_REGIME"
else: self.volcano_bias = "NEUTRAL"
return self.volcano_bias

# ===== EYE 2: RADAR < 0.4 GATE =====
def check_radar(self, timeframe):
df = self.get_rates(timeframe)
if df is None or len(df) < 20: return 1.0
df = pd.DataFrame(df)
htf_rh = df['high'].rolling(20).max().iloc[-1]
htf_rl = df['low'].rolling(20).min().iloc[-1]
htf_atr = self.get_atr(df)
if htf_atr == 0: return 1.0
return (htf_rh - htf_rl) / (htf_atr * 1.0)

# ===== EYE 1B: EQUILIBRIUM BOX =====
def find_equilibrium_box(self, start_time, end_time, timeframe):
rates = self.safe_mt5(mt5.copy_rates_range, self.symbol, timeframe, start_time, end_time)
if rates is None or len(rates) == 0: return {}
df = pd.DataFrame(rates)
hh, ll = df['high'].max(), df['low'].min()
equilibrium, atr = (hh + ll) / 2, self.get_atr(df)
self.equilibrium_box = {"hh": hh, "ll": ll, "eq": equilibrium, "atr4": atr * 4}
return self.equilibrium_box

# ===== EYE 3: OPPOSITE ALIGNMENT 5M =====
def check_opposite_arrow(self, timeframe):
df = self.get_rates(timeframe)
if df is None or len(df) < 25: return None
df = pd.DataFrame(df)
[8/14/2026 10:37 AM] Oghenetega Afabor: c, o = df['close'], df['open']
ema20 = self.get_ema(df, 20)
bull_engulf = (c.iloc[-1] > o.iloc[-1]) and (c.iloc[-2] < o.iloc[-2]) and (c.iloc[-1] > o.iloc[-2]) and (o.iloc[-1] < c.iloc[-2]) and (c.iloc[-1] > ema20.iloc[-1])
bear_engulf = (c.iloc[-1] < o.iloc[-1]) and (c.iloc[-2] > o.iloc[-2]) and (c.iloc[-1] < o.iloc[-2]) and (o.iloc[-1] > c.iloc[-2]) and (c.iloc[-1] < ema20.iloc[-1])
if bull_engulf: return "BUY"
if bear_engulf: return "SELL"
return None

# ===== STATIONS =====
def station1_check(self):
if self.station != 0: return
radar = self.check_radar(mt5.TIMEFRAME_M3)
bias = self.update_volcano_bias()
if radar < self.cfg['radar_gate'] and bias != "NEUTRAL":
start = datetime.now() - timedelta(hours=4)
box = self.find_equilibrium_box(start, datetime.now(), mt5.TIMEFRAME_M3)
if box:
self.place_order(box['eq'], box['atr4'], bias, "STATION1")
self.station = 1
self.logger.log(f"S1 ARMED: {bias} at EQ {box['eq']:.2f} Radar:{radar:.2f}")

def station2_check(self):
if self.station != 1: return
arrow = self.check_opposite_arrow(mt5.TIMEFRAME_M5)
if arrow and arrow == self.volcano_bias.replace("_REGIME",""):
df_5m = self.get_rates(mt5.TIMEFRAME_M5)
atr = self.get_atr(df_5m)
price = df_5m['close'].iloc[-1]
self.place_order(price, atr*4, self.volcano_bias, "STATION2")
self.entry_price_s2 = price
self.s2_sl_intel = price - atr*4 if self.volcano_bias=="BULL_REGIME" else price + atr*4
self.station = 2
self.logger.log(f"S2 ACTIVE: Liquidity Grab {self.volcano_bias}")

def station2_monitor(self):
if self.station != 2: return
tick = self.safe_mt5(mt5.symbol_info_tick, self.symbol)
if tick is None: return
current_price = tick.bid
if (self.volcano_bias=="BULL_REGIME" and current_price <= self.s2_sl_intel) or (self.volcano_bias=="BEAR_REGIME" and current_price >= self.s2_sl_intel):
self.arm_s3_flip = True
self.station = 3
self.close_position("S2_DIED")
self.logger.log("S2 DIED. ARMING S3 FLIP")
elif self.price_realigned_before_equilibrium():
self.arm_s3_flip = False
self.station = 0
self.logger.log("S2 Realigned. Canceling S3.")

def station3_check(self):
if self.station != 3 or not self.arm_s3_flip: return
tick = self.safe_mt5(mt5.symbol_info_tick, self.symbol)
if tick is None: return
current_price, eq = tick.bid, self.equilibrium_box.get('eq', 0)
if eq != 0 and abs(current_price - eq) < self.equilibrium_box['atr4'] * 0.1:
opposite_bias = "BEAR_REGIME" if self.volcano_bias=="BULL_REGIME" else "BULL_REGIME"
self.place_order(eq, self.equilibrium_box['atr4'], opposite_bias, "STATION3_FLIP")
self.arm_s3_flip, self.station = False, 0
self.logger.log(f"S3 FLIP: {opposite_bias} at EQ")

def price_realigned_before_equilibrium(self):
tick = self.safe_mt5(mt5.symbol_info_tick, self.symbol)
if tick is None or self.entry_price_s2 == 0: return False
move = abs(tick.bid - self.entry_price_s2)
return move >= self.equilibrium_box.get('atr4', 999)

def place_order(self, price, sl_distance, bias, comment):
symbol_info = self.safe_mt5(mt5.symbol_info, self.symbol)
account = self.safe_mt5(mt5.account_info)
if symbol_info is None or account is None: return

risk_amount = account.balance * (self.risk_percent / 100.0)
lot = risk_amount / (sl_distance * symbol_info.trade_tick_value)
[8/14/2026 10:37 AM] Oghenetega Afabor: lot = max(symbol_info.volume_min, min(round(lot, 2), symbol_info.volume_max))

request = {
"action": mt5.TRADE_ACTION_DEAL, "symbol": self.symbol, "volume": lot,
"type": mt5.ORDER_TYPE_BUY if "BULL" in bias else mt5.ORDER_TYPE_SELL,
"price": price, "magic": self.magic, "comment": comment,
"sl": price - sl_distance if "BULL" in bias else price + sl_distance,
"tp": price + sl_distance * self.cfg['tp_rr'] if "BULL" in bias else price - sl_distance * self.cfg['tp_rr'],
}
result = self.safe_mt5(mt5.order_send, request)
self.logger.log(f"ORDER SENT: {bias} {lot}LOT @ {price:.2f} | Result: {result.retcode if result else 'FAILED'}")

def close_position(self, reason):
self.logger.log(f"CLOSING POSITION REASON: {reason}")
# Add mt5.positions_get + order_close logic here

def run(self):
self.logger.log("8ATR BEAST STARTED - AUTONOMOUS MODE")
while True:
try:
self.station1_check()
self.station2_check()
self.station2_monitor()
self.station3_check()
time.sleep(self.cfg['check_interval_seconds'])
except Exception as e:
self.logger.log(f"CRITICAL ERROR: {e}. Restarting loop in 30s")
time.sleep(30)

if name == "main":
# AUTO-RESTART ON BOOT
with open('config.json') as f:
config = json.load(f)

if not mt5.initialize():
print("MT5 Initialize failed. Is MT5 open?")
quit()

bot = ATR8CircleBot(config)
bot.run()
