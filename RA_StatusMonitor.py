# Room Alert ESP32 Monitor V4.3
# Andrew Bowman 2026
# https://docs.sunfounder.com/projects/umsk/en/latest/04_pi_pico/pico_lesson26_lcd.html
# https://microcontrollerslab.com/micropython-openweathermap-api-esp32-esp8266-sensorless-weather-station/
# AI assistance from Copilot was used in the creation of this.
#
# V4.3 stability changes:
#  - Every fetch/ping is wrapped in try/except so one network error no longer kills the loop
#  - HTTP requests have a timeout so a stalled HTTPS connection can't hang forever
#  - Wi-Fi is checked and reconnected each cycle
#  - Room Alert page is streamed in small chunks instead of loaded whole (avoids MemoryError)
#  - Hardware watchdog reboots the board if anything still hangs
#  - Display shows "Err" when a location can't be read, instead of a stale temperature
import time
import socket
import tm1637
import machine
from machine import Pin
tm = [
    tm1637.TM1637(clk=Pin(1), dio=Pin(0)),
    tm1637.TM1637(clk=Pin(3), dio=Pin(2)),
    tm1637.TM1637(clk=Pin(5), dio=Pin(4))
]

try:
  import urequests as requests
except:
  import requests

try:
  import ujson as json
except:
  import json

import network

import esp
esp.osdebug(None)

import gc
gc.collect()

HTTP_TIMEOUT = 10        # seconds per Room Alert request
PING_TIMEOUT = 2000      # ms per TCP ping
LOOP_DELAY = 60          # seconds between refreshes
WIFI_TIMEOUT = 30        # seconds to wait for Wi-Fi before giving up / rebooting
WDT_TIMEOUT = 60000      # ms; board reboots if not fed this often
USE_WATCHDOG = True      # set False while developing in Thonny (Ctrl+C would trigger a reboot)

MARKER = b"                                            <b>" # Find this on line 265 in the Room Alert HTML.  The Temp is right after it.
END_MARKER = "°F".encode()

led6 = Pin(6, Pin.OUT)
led7 = Pin(7, Pin.OUT)
led8 = Pin(8, Pin.OUT)
led9 = Pin(9, Pin.OUT)
led10 = Pin(10, Pin.OUT)
led20 = Pin(20, Pin.OUT)
led21 = Pin(21, Pin.OUT)

led6.value(1)
led7.value(1)
led8.value(1)
led9.value(1)
led10.value(1)
led20.value(1)
led21.value(1)

with open("config.json") as f:
    config = json.load(f)
RA_URLs = []
for entry in config["RA_URLs"]:
    RA_URLs.append({
        "url": entry["url"],
        "location": entry["location"]
    })
PING_URLs = []
for entry in config["PING_TARGETS"]:
    PING_URLs.append({
        "url": entry["url"],
        "port": entry["port"],
        "led": Pin(entry["led"], Pin.OUT)
    })
ssid = config["wifi"]["ssid"]
password = config["wifi"]["password"]

wdt = None


def feed():
    if wdt:
        wdt.feed()


station = network.WLAN(network.STA_IF)
station.active(True)


def wifi_connect():
    if station.isconnected():
        return True
    print("Connecting to Wi-Fi...")
    try:
        station.disconnect()
    except Exception:
        pass
    station.connect(ssid, password)
    start = time.time()
    while not station.isconnected():
        if time.time() - start > WIFI_TIMEOUT:
            print("Wi-Fi connect timed out")
            return False
        feed()
        time.sleep(1)
    print('Connection successful')
    print(station.ifconfig())
    return True


def show_error(display):
    try:
        # E r r blank
        display.write([0b01111001, 0b01010000, 0b01010000, 0])
    except Exception:
        pass


def print_temp(display, f):

    if f < -9.9:
        display.show('lo')
        return
    if f > 99.9:
        display.show('hi')
        return
    raw = "{:4.2f}".format(f)   # e.g. "67.7"     # Format with one decimal
    dot_pos = raw.index('.')    # e.g. 2     # Find decimal BEFORE removing it
    s = raw.replace('.', '')    # "677"     # Remove the dot
    segs = display.encode_string(s)     # Encode the digits (3 digits + 1 blank)
    segs[dot_pos - 1] |= 0x80     # Add decimal point to the correct digit
    segs[-1] = 0b01110001      # Replace last digit with raw segment pattern for 'F'
    display.write(segs)     # Write raw segments directly


def fetch_temp(url):
    # Stream the page and stop as soon as the temperature is found,
    # so the whole HTML never has to fit in RAM at once.
    try:
        r = requests.get(url, timeout=HTTP_TIMEOUT)
    except TypeError:
        # very old urequests builds don't accept timeout=; update MicroPython if you see this
        print("urequests has no timeout support - update firmware")
        r = requests.get(url)
    try:
        if r.status_code != 200:
            raise OSError("HTTP %d" % r.status_code)
        buf = b""
        keep = len(MARKER) + 16
        found = -1
        while True:
            chunk = r.raw.read(512)
            if not chunk:
                return None
            buf += chunk
            if found == -1:
                found = buf.find(MARKER)
                if found == -1:
                    buf = buf[-keep:]       # keep tail in case marker spans chunks
                    continue
                buf = buf[found + len(MARKER):]
                found = 0
            end = buf.find(END_MARKER)
            if end != -1:
                return float(buf[:end].decode().strip())
            if len(buf) > 128:              # marker found but no °F close by: page format changed
                return None
    finally:
        r.close()


def tcp_ping(host, port=80, timeout=PING_TIMEOUT):
    s = None
    start = time.ticks_ms()
    try:
        addr = socket.getaddrinfo(host, port)[0][-1]
        s = socket.socket()
        s.settimeout(timeout / 1000)
        s.connect(addr)
        return True, time.ticks_diff(time.ticks_ms(), start)
    except Exception as e:
        return False, str(e)
    finally:
        if s:
            try:
                s.close()
            except Exception:
                pass


def run_cycle():
    if not wifi_connect():
        for d in tm:
            show_error(d)
        for entry in PING_URLs:
            entry["led"].value(1)
        return

    for i, entry in enumerate(RA_URLs):
        location = entry["location"]
        try:
            Temp = fetch_temp(entry["url"])
            if Temp is None:
                print(location, "temperature not found")
                show_error(tm[i])
            else:
                print(location, " temperature:", Temp)
                print_temp(tm[i], Temp)
        except Exception as e:
            print(location, "fetch failed:", e)
            show_error(tm[i])
        gc.collect()
        feed()

    for entry in PING_URLs:
        host = entry["url"]
        led = entry["led"]
        ok, info = tcp_ping(host, entry["port"])
        if ok:
            print(host, "reachable, latency:", info, "ms")
            led.value(0)
        else:
            print(host, "UNREACHABLE:", info)
            led.value(1)
        feed()

    gc.collect()
    print("Free memory:", gc.mem_free())


wifi_connect()

if USE_WATCHDOG:
    wdt = machine.WDT(timeout=WDT_TIMEOUT)

failures = 0
while True:
    try:
        run_cycle()
        failures = 0
    except Exception as e:
        # Anything unexpected: log it and keep going; reboot if it keeps happening
        failures += 1
        print("Cycle error:", e)
        if failures >= 5:
            print("Too many errors, rebooting")
            time.sleep(1)
            machine.reset()

    for _ in range(LOOP_DELAY):     # sleep in 1 s steps so the watchdog keeps getting fed
        feed()
        time.sleep(1)
