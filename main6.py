#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import time
import asyncio
import websockets
import json
import threading
import signal
from rpi_ws281x import *
from pcf8575 import PCF8575
from datetime import datetime, timezone
import argparse
import os
import uuid

# --- Импорт для PCA9685 ---
import board
import busio
from adafruit_pca9685 import PCA9685

# === Глобальные переменные ===
strips = {}  # {"strip1": Adafruit_NeoPixel, "strip2": ...}
pcf = None
# --- НОВОЕ: PCA9685 ---
pca = None
pca_i2c = None

websocket = None
connected = False
last_sensor_states = None
config_sent = False
config = None
stop_animation = False

# Текущие настройки света — по лентам
current_brightness_pct = {"strip1": 50, "strip2": 50}
current_color = {"strip1": Color(255, 255, 255), "strip2": Color(255, 255, 255)}

# Маппинги устройств
sensor_name_to_pin = {}
# --- НОВОЕ: Маппинги для PCA9685 (реле и ШИМ) ---
relay_name_to_channel = {}
pwm_name_to_channel = {}
channel_to_relay_name = {}
channel_to_pwm_name = {}

# === Описания событий сенсоров ===
SENSOR_DESCRIPTIONS = {
    "door": {
        1: "Дверь открыта",
        0: "Дверь закрыта"
    },
    "motion": {
        1: "Сработал датчик движения",
        0: "Нет движения"
    },
    "smoke": {
        1: "Сработал датчик дыма",
        0: "Нет задымления"
    },
    "volume": {
        1: "Сработал датчик объёма",
        0: "Объём - нет изменений"
    }
}

# === Загрузка конфигурации ===
def load_config():
    config_path = "config.json"
    if not os.path.exists(config_path):
        print(f"Ошибка: файл {config_path} не найден.")
        return None
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"Ошибка чтения config.json: {e}")
        return None

config = load_config()
if config is None:
    raise RuntimeError("Не удалось загрузить config.json")

DEVICE_ID = config["pc"]
CAPABILITIES = config.get("capabilities", {})

# Настройки общие для лент
LED_FREQ_HZ = 800000
LED_DMA = 10
LED_BRIGHTNESS = 120  # начальная яркость (будет переопределена)
LED_INVERT = False

# Пины GPIO для лент
STRIP_PINS = {
    "strip1": 18,
    "strip2": 13
}

# Настройки PCF8575
I2C_PORT = 1
PCF_ADDRESS = 0x20
POLL_INTERVAL = 0.05  # 50 мс

# --- НОВОЕ: Настройки PCA9685 ---
PCA_ADDRESS = 0x40 # Адрес PCA9685 по умолчанию
PCA_FREQUENCY = 50 # Частота ШИМ (Гц)

# Список доступных команд для ленты
AVAILABLE_COMMANDS = {
    "colorWipe": True,
    "theaterChase": True,
    "rainbow": True,
    "rainbowCycle": True,
    "theaterChaseRainbow": True,
    "clear": True,
}

# WebSocket URL — pc используется ТОЛЬКО здесь
WS_URL = f"wss://kabina.cariot.ru?pc={DEVICE_ID}"

# === Цвета для новых команд ===
COLOR_MAP = {
    "red": (255, 0, 0),
    "green": (0, 255, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "purple": (128, 0, 128),
    "orange": (255, 165, 0),
    "white": (255, 255, 255),
}

# === Вспомогательные функции ===

def get_iso_timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

def build_device_mappings():
    """Строит маппинги имён устройств → пинов и каналов и обратно"""
    global sensor_name_to_pin
    # --- НОВОЕ: Маппинги для PCA9685 (реле и ШИМ) ---
    global relay_name_to_channel, pwm_name_to_channel, channel_to_relay_name, channel_to_pwm_name

    sensors_config = CAPABILITIES.get("sensors", {})
    # --- УБРАНО: relays_config ---
    # --- НОВОЕ: Конфигурация PCA9685 для реле и ШИМ ---
    pca_config = CAPABILITIES.get("pca9685", {})

    sensor_name_to_pin.clear()
    # --- НОВОЕ: Очистка PCA9685 маппингов ---
    relay_name_to_channel.clear()
    pwm_name_to_channel.clear()
    channel_to_relay_name.clear()
    channel_to_pwm_name.clear()

    # --- НОВОЕ: Парсинг PCA9685 конфига ---
    for name, config_details in pca_config.items():
        if isinstance(config_details, dict):
             # Если в конфиге объект, например {"light1": {"channel": 1, "type": "relay"}}
             channel_num = config_details.get("channel")
             dev_type = config_details.get("type") # "relay" или "pwm"
        else:
             # Если в конфиге просто число, например {"light1": 1}, считаем его реле
             channel_num = config_details
             dev_type = "relay" # По умолчанию

        if channel_num is None:
            print(f"[WARN] Нет номера канала для PCA9685 '{name}' в конфиге.")
            continue

        channel = channel_num - 1 # Нумерация каналов от 0 до 15
        if 0 <= channel <= 15:
            if dev_type == "relay":
                relay_name_to_channel[name] = channel
                channel_to_relay_name[channel] = name
            elif dev_type == "pwm":
                pwm_name_to_channel[name] = channel
                channel_to_pwm_name[channel] = name
            else:
                print(f"[WARN] Неизвестный тип устройства PCA9685 '{dev_type}' для '{name}'. Используйте 'relay' или 'pwm'.")
        else:
            print(f"[WARN] Неверный номер канала PCA9685 {channel_num} для '{name}'. Должен быть от 1 до 16.")

    # --- УБРАНО: Логика для relay_name_to_pin и pin_to_relay_name ---
    # --- ДОБАВЛЕНО: Логика для sensor_name_to_pin (только входы на PCF) ---
    for name, num in sensors_config.items():
        pin = num - 1 # Нумерация пинов от 0 до 15
        if 0 <= pin <= 15:
            sensor_name_to_pin[name] = pin
            # pin_to_sensor_name не нужен для текущей логики, но можно оставить если понадобится
        else:
            print(f"[WARN] Неверный номер пина PCF8575 {num} для сенсора '{name}'. Должен быть от 1 до 16.")


    print(f"[INIT] Сенсоры (PCF8575): {sensor_name_to_pin}")
    print(f"[INIT] Реле (PCA9685): {relay_name_to_channel}")
    print(f"[INIT] PCA9685 ШИМ: {pwm_name_to_channel}")


def get_current_sensor_states():
    """Возвращает текущее состояние сенсоров по именам: {'door': 1, ...}"""
    if pcf is None:
        return {}
    state_list = tuple(bool(pin) for pin in pcf.port)
    sensors = {}
    for name, pin in sensor_name_to_pin.items():
        sensors[name] = 1 if state_list[pin] else 0
    return sensors

def get_current_state_by_name():
    """Возвращает состояние всех устройств по именам (для get_state)"""
    state_dict = {"sensors": {}}

    # Состояние сенсоров (только PCF)
    if pcf is not None:
        state_list = tuple(bool(pin) for pin in pcf.port)
        for name, pin in sensor_name_to_pin.items():
            state_dict["sensors"][name] = 1 if state_list[pin] else 0

    # --- НОВОЕ: Состояние PCA9685 (реле и ШИМ) ---
    state_dict["relays"] = {}
    state_dict["pwm"] = {}
    if pca is not None:
        # Реле: состояние как 0 или 100%
        for name, channel in relay_name_to_channel.items():
            raw_duty = pca.channels[channel].duty_cycle
            percent_duty = 100.0 if raw_duty > 0 else 0.0
            state_dict["relays"][name] = percent_duty # 0 или 100

        # ШИМ: состояние как процент
        for name, channel in pwm_name_to_channel.items():
            raw_duty = pca.channels[channel].duty_cycle
            percent_duty = (raw_duty / 0xFFFF) * 100
            state_dict["pwm"][name] = round(percent_duty, 2) # Округляем для читаемости

    return state_dict

def get_description(sensor_name, value):
    """Возвращает описание для сенсора"""
    if sensor_name in SENSOR_DESCRIPTIONS:
        return SENSOR_DESCRIPTIONS[sensor_name].get(value, f"{sensor_name}: {value}")
    state_str = "активно" if value else "неактивно"
    return f"Сенсор {sensor_name} {state_str}"

def create_sensor_event(sensor_name, value):
    """Создаёт событие для сенсора"""
    return {
        "msg_id": str(uuid.uuid4()),
        "type": "event",
        "timestamp": get_iso_timestamp(),
        "payload": {
            "event_type": "alarm",
            "source": sensor_name,
            "value": bool(value),
            "description": get_description(sensor_name, value)
        }
    }

def get_config_message():
    config_copy = config.copy()
    config_copy.pop("pc", None)
    return {
        "timestamp": get_iso_timestamp(),
        "payload": {
            "config": config_copy
        }
    }

def create_command_response(msg_id, status, current_state=None, error_details=None):
    response = {
        "msg_id": msg_id,
        "timestamp": get_iso_timestamp(),
        "type": "response",
        "payload": {
            "status": status
        }
    }
    if current_state is not None:
        response["payload"]["current_state"] = current_state
    if error_details:
        response["payload"]["error_details"] = error_details
    return response

# === LED-ленты функции ===

def set_all_pixels(strip, color):
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, color)
    strip.show()

def set_connection_status(connected_flag):
    global connected
    connected = connected_flag
    color = Color(0, 255, 0) if connected else Color(255, 0, 0)
    for strip in strips.values():
        set_all_pixels(strip, color)
    print(f"Установлен статус: {'подключено' if connected else 'не подключено'} — ленты {'зелёные' if connected else 'красные'}")

def colorWipe(strip, color, wait_ms=50):
    global stop_animation
    for i in range(strip.numPixels()):
        if stop_animation:
            break
        strip.setPixelColor(i, color)
        strip.show()
        time.sleep(wait_ms/1000.0)

def theaterChase(strip, color, wait_ms=50, iterations=10):
    global stop_animation
    for j in range(iterations):
        if stop_animation:
            break
        for q in range(3):
            if stop_animation:
                break
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, color)
            strip.show()
            time.sleep(wait_ms/1000.0)
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, 0)
            if stop_animation:
                break

def wheel(pos):
    if pos < 85:
        return Color(pos * 3, 255 - pos * 3, 0)
    elif pos < 170:
        pos -= 85
        return Color(255 - pos * 3, 0, pos * 3)
    else:
        pos -= 170
        return Color(0, pos * 3, 255 - pos * 3)

def rainbow(strip, wait_ms=20, iterations=1):
    global stop_animation
    for j in range(256*iterations):
        if stop_animation:
            break
        for i in range(strip.numPixels()):
            strip.setPixelColor(i, wheel((i+j) & 255))
        strip.show()
        time.sleep(wait_ms/1000.0)

def rainbowCycle(strip, wait_ms=20, iterations=5):
    global stop_animation
    for j in range(256*iterations):
        if stop_animation:
            break
        for i in range(strip.numPixels()):
            strip.setPixelColor(i, wheel((int(i * 256 / strip.numPixels()) + j) & 255))
        strip.show()
        time.sleep(wait_ms/1000.0)

def theaterChaseRainbow(strip, wait_ms=50):
    global stop_animation
    for j in range(256):
        if stop_animation:
            break
        for q in range(3):
            if stop_animation:
                break
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, wheel((i+j) % 255))
            strip.show()
            time.sleep(wait_ms/1000.0)
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, 0)
            if stop_animation:
                break

def clear(strip):
    global stop_animation
    stop_animation = True
    time.sleep(0.1)
    stop_animation = False
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, Color(0,0,0))
    strip.show()

def apply_light_settings(strip_name, brightness_pct=None, color_tuple=None):
    global current_brightness_pct, current_color, strips, stop_animation

    if strip_name not in strips:
        print(f"Лента {strip_name} не инициализирована")
        return

    strip = strips[strip_name]

    stop_animation = True
    time.sleep(0.1)
    stop_animation = False

    if brightness_pct is not None:
        current_brightness_pct[strip_name] = brightness_pct
    if color_tuple is not None:
        r, g, b = color_tuple
        current_color[strip_name] = Color(r, g, b)

    brightness_pct_now = current_brightness_pct[strip_name]
    if brightness_pct_now < 10:
        clear(strip)
        return

    brightness = int((brightness_pct_now / 100.0) * 255)
    brightness = max(0, min(255, brightness))
    strip.setBrightness(brightness)

    for i in range(strip.numPixels()):
        strip.setPixelColor(i, Color(0,0,0))
    strip.show()
    time.sleep(0.01)
    set_all_pixels(strip, current_color[strip_name])

def execute_command(strip_name, command, data):
    if strip_name not in strips:
        print(f"Лента {strip_name} не найдена")
        return

    strip = strips[strip_name]

    if command not in AVAILABLE_COMMANDS or not AVAILABLE_COMMANDS[command]:
        print(f"Команда {command} недоступна.")
        return

    try:
        if command == "colorWipe":
            r = data.get("r", 255)
            g = data.get("g", 0)
            b = data.get("b", 0)
            colorWipe(strip, Color(r, g, b))
        elif command == "theaterChase":
            r = data.get("r", 127)
            g = data.get("g", 127)
            b = data.get("b", 127)
            theaterChase(strip, Color(r, g, b))
        elif command == "rainbow":
            rainbow(strip)
        elif command == "rainbowCycle":
            rainbowCycle(strip)
        elif command == "theaterChaseRainbow":
            theaterChaseRainbow(strip)
        elif command == "clear":
            clear(strip)
        else:
            print(f"Неизвестная команда: {command}")
    except Exception as e:
        print(f"Ошибка при выполнении команды {command} на {strip_name}: {e}")

# --- НОВОЕ: Функции управления PCA9685 ---
def set_pwm_output(pwm_name, value):
    """
    Устанавливает значение ШИМ для устройства PCA9685.
    value: float от 0.0 до 100.0 (проценты)
    """
    if pca is None:
        print(f"[ERROR] PCA9685 не инициализирован.")
        return False

    if pwm_name not in pwm_name_to_channel:
        print(f"[ERROR] Неизвестное имя PCA9685 PWM: {pwm_name}")
        return False

    channel = pwm_name_to_channel[pwm_name]
    # Преобразуем процент в значение duty_cycle (0 - 0xFFFF)
    duty_cycle = int((value / 100.0) * 0xFFFF)
    duty_cycle = max(0, min(0xFFFF, duty_cycle)) # Ограничиваем диапазон

    try:
        pca.channels[channel].duty_cycle = duty_cycle
        print(f"[PCA9685] Установлен канал {channel} ({pwm_name}) на {value}% (duty_cycle: {duty_cycle})")
        return True
    except Exception as e:
        print(f"[ERROR] Ошибка установки PCA9685 {pwm_name}: {e}")
        return False

def set_relay_output(relay_name, on):
    """
    Устанавливает значение реле PCA9685 (включено/выключено).
    on: bool
    """
    if pca is None:
        print(f"[ERROR] PCA9685 не инициализирован.")
        return False

    if relay_name not in relay_name_to_channel:
        print(f"[ERROR] Неизвестное имя PCA9685 реле: {relay_name}")
        return False

    channel = relay_name_to_channel[relay_name]
    duty_cycle = 0xFFFF if on else 0 # Вкл - 100%, Выкл - 0%

    try:
        pca.channels[channel].duty_cycle = duty_cycle
        print(f"[PCA9685] Установлен канал {channel} ({relay_name}) {'вкл' if on else 'выкл'} (duty_cycle: {duty_cycle})")
        return True
    except Exception as e:
        print(f"[ERROR] Ошибка установки PCA9685 реле {relay_name}: {e}")
        return False

# === Обработчик WebSocket ===

async def send_via_websocket(data):
    global websocket, config_sent
    try:
        if websocket is None:
            print("[CONNECT] Подключаюсь к серверу...")
            websocket = await websockets.connect(WS_URL)
            print("[CONNECT] Подключено!")
            set_connection_status(True)
            config_sent = False

        if not config_sent:
            config_msg = get_config_message()
            # --- ИСПРАВЛЕНО: Добавлен ensure_ascii=False ---
            await websocket.send(json.dumps(config_msg, ensure_ascii=False))
            print(f"[SEND] Отправлен конфиг: {json.dumps(config_msg, ensure_ascii=False)}")
            config_sent = True

        # --- ИСПРАВЛЕНО: Добавлен ensure_ascii=False ---
        await websocket.send(json.dumps(data, ensure_ascii=False))
        print(f"[SEND] Отправлено: {json.dumps(data, ensure_ascii=False)}")

    except Exception as e:
        print(f"[ERROR] Ошибка отправки: {e}")
        websocket = None
        set_connection_status(False)

async def listen_for_commands():
    global websocket, current_brightness_pct, current_color
    try:
        async for message in websocket:
            if isinstance(message, bytes):
                message = message.decode('utf-8', errors='replace')
                print(f"[RECV] Декодировано из bytes: {repr(message)}")
            else:
                print(f"[RECV] Получено (сырое): {repr(message)}")

            try:
                wrapper = json.loads(message)
            except json.JSONDecodeError:
                print(f"[DEBUG] Сервер прислал НЕ JSON: {message[:100]!r}")
                if "Неизвестный агент" in message or "Unknown agent" in message:
                    print("[ERROR] Сервер отказал: Неизвестный агент")
                    await websocket.close()
                    return
                continue

            msg_id = wrapper.get("msg_id")
            cmd_payload = wrapper.get("payload")

            if not isinstance(cmd_payload, dict):
                if msg_id:
                    resp = create_command_response(msg_id, "invalid_command", error_details="payload must be object")
                    await websocket.send(json.dumps(resp, ensure_ascii=False))
                continue

            command_type = cmd_payload.get("command")

            # === Обработка get_state ===
            if command_type == "get_state":
                target = cmd_payload.get("target")
                full_state = get_current_state_by_name()
                
                if target == "all":
                    payload = full_state
                elif target == "sensors":
                    payload = {"sensors": full_state["sensors"]}
                elif target == "relays":
                    payload = {"relays": full_state["relays"]}
                elif target == "pwm":
                    payload = {"pwm": full_state["pwm"]}
                else:
                    # Неизвестный target — ошибка
                    if msg_id:
                        resp = create_command_response(
                            msg_id,
                            "invalid_command",
                            error_details=f"Unsupported target for get_state: {target}. Use 'all', 'sensors', 'relays', or 'pwm'."
                        )
                        await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                response = {
                    "msg_id": msg_id,
                    "timestamp": get_iso_timestamp(),
                    "type": "response",
                    "payload": payload
                }
                await websocket.send(json.dumps(response, ensure_ascii=False))
                print(f"[SEND] Отправлен ответ на get_state (target={target}): {json.dumps(response)}")
                continue

            # === Обработка set_output (теперь только PCA9685) ===
            if command_type == "set_output":
                target = cmd_payload.get("target")
                value = cmd_payload.get("value")

                # Проверка на PCA9685 реле
                if target in relay_name_to_channel:
                    if not isinstance(value, bool):
                         error = f"Value for PCA9685 relay {target} must be boolean."
                         print(f"[ERROR] {error}")
                         if msg_id:
                             resp = create_command_response(msg_id, "error", error_details=error)
                             await websocket.send(json.dumps(resp, ensure_ascii=False))
                         continue

                    success = set_relay_output(target, value)
                    if success:
                        current_state_by_name = get_current_state_by_name()
                        if msg_id:
                            resp = create_command_response(msg_id, "success", current_state=current_state_by_name)
                            await websocket.send(json.dumps(resp, ensure_ascii=False))
                        print(f"[INFO] Установлено PCA9685 реле {target} = {'вкл' if value else 'выкл'}")
                    else:
                        error = f"Failed to set PCA9685 relay {target} = {value}"
                        if msg_id:
                            resp = create_command_response(msg_id, "error", error_details=error)
                            await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                # Проверка на PCA9685 ШИМ
                if target in pwm_name_to_channel:
                    if not isinstance(value, (int, float)) or not (0 <= value <= 100):
                         error = f"Value for PCA9685 PWM {target} must be a number between 0 and 100."
                         print(f"[ERROR] {error}")
                         if msg_id:
                             resp = create_command_response(msg_id, "error", error_details=error)
                             await websocket.send(json.dumps(resp, ensure_ascii=False))
                         continue

                    success = set_pwm_output(target, float(value))
                    if success:
                        current_state_by_name = get_current_state_by_name()
                        if msg_id:
                            resp = create_command_response(msg_id, "success", current_state=current_state_by_name)
                            await websocket.send(json.dumps(resp, ensure_ascii=False))
                        print(f"[INFO] Установлено PCA9685 PWM {target} = {value}%")
                    else:
                        error = f"Failed to set PCA9685 PWM {target} = {value}%"
                        if msg_id:
                            resp = create_command_response(msg_id, "error", error_details=error)
                            await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                # Если target не найден ни среди реле, ни среди ШИМ
                error = f"Unknown target: {target} (not found in PCA9685 relays or PWM)"
                print(f"[ERROR] {error}")
                if msg_id:
                    resp = create_command_response(msg_id, "error", error_details=error)
                    await websocket.send(json.dumps(resp, ensure_ascii=False))
                continue

            # === Обработка команд для LED-ленты ===
            if command_type in AVAILABLE_COMMANDS:
                target = cmd_payload.get("target", "strip1")
                if target not in ["strip1", "strip2"]:
                    if msg_id:
                        resp = create_command_response(msg_id, "error", error_details=f"Invalid target: {target}")
                        await websocket.send(json.dumps(resp, ensure_ascii=False))
                    continue

                thread = threading.Thread(target=execute_command, args=(target, command_type, cmd_payload))
                thread.start()
                continue

            # === Обработка нового формата light ===
            if "light" in cmd_payload and isinstance(cmd_payload["light"], dict):
                light_settings = cmd_payload["light"]
                target = light_settings.get("target", "strip1")
                if target not in ["strip1", "strip2"]:
                    print(f"[WARN] Неверная цель ленты: {target}")
                    continue

                brightness_pct = None
                color_tuple = None

                if "brightness" in light_settings:
                    try:
                        brightness_pct = int(light_settings["brightness"])
                        brightness_pct = max(0, min(100, brightness_pct))
                    except (ValueError, TypeError):
                        print(f"[WARN] Некорректное значение brightness: {light_settings['brightness']}")

                if "color" in light_settings:
                    color_name = light_settings["color"].lower()
                    if color_name in COLOR_MAP:
                        color_tuple = COLOR_MAP[color_name]
                    else:
                        print(f"[WARN] Неизвестный цвет: {color_name}")

                apply_light_settings(target, brightness_pct, color_tuple)
                continue

            # Неизвестная команда
            if msg_id:
                resp = create_command_response(msg_id, "invalid_command", error_details=f"Unknown command: {command_type}")
                await websocket.send(json.dumps(resp, ensure_ascii=False))

    except websockets.exceptions.ConnectionClosed:
        print("[CONNECT] Соединение закрыто сервером.")
        websocket = None
        set_connection_status(False)
    except Exception as e:
        print(f"[ERROR] Ошибка приёма: {e}")
        websocket = None
        set_connection_status(False)

# === Основной цикл опроса сенсоров ===

async def poll_sensors_loop():
    global last_sensor_states
    print(f"Опрос PCF8575 каждые {POLL_INTERVAL} сек.")
    try:
        last_sensor_states = get_current_sensor_states()

        while True:
            if websocket is None:
                await asyncio.sleep(1)
                continue

            current_states = get_current_sensor_states()

            for name, current_val in current_states.items():
                prev_val = last_sensor_states.get(name)
                if prev_val != current_val:
                    event = create_sensor_event(name, current_val)
                    print(f"[EVENT] {event}")
                    await send_via_websocket(event)

            last_sensor_states = current_states
            await asyncio.sleep(POLL_INTERVAL)

    except asyncio.CancelledError:
        print("[INFO] poll_sensors_loop остановлен.")
    except Exception as e:
        print(f"[ERROR] poll_sensors_loop: {e}")

# === Функция для корректного завершения ===

def turn_off_all():
    global strips, pcf, pca # --- НОВОЕ: Добавлен pca ---
    print("Выключение всех устройств...")

    # --- УБРАНО: Логика для pcf.relays ---
    # print("Все реле выключены.")

    # --- НОВОЕ: Выключение PCA9685 реле и ШИМ ---
    if pca is not None:
        try:
            for channel in range(16): # Выключаем все каналы
                pca.channels[channel].duty_cycle = 0
            print("Все каналы PCA9685 выключены.")
        except Exception as e:
            print(f"Ошибка при выключении PCA9685: {e}")

    for strip in strips.values():
        try:
            clear(strip)
        except Exception as e:
            print(f"Ошибка при очистке ленты: {e}")
    print("Все LED-ленты очищены.")

def cleanup_and_exit(signum=None, frame=None):
    print("\nЗавершение работы...")
    turn_off_all()
    if websocket is not None:
        asyncio.create_task(websocket.close())
        print("WebSocket закрыт.")
    # --- НОВОЕ: Закрытие I2C и PCA9685 ---
    if pca is not None:
        try:
            pca.deinit()
            print("PCA9685 отключен.")
        except:
            pass
    if pca_i2c is not None:
        try:
            pca_i2c.deinit()
            print("I2C шина отключена.")
        except:
            pass
    exit(0)

# === Основная программа ===

async def main():
    global strips, pcf
    # --- НОВОЕ: PCA9685 ---
    global pca, pca_i2c

    # Инициализация лент
    for strip_name in ["strip1", "strip2"]:
        strip_config = CAPABILITIES.get(strip_name, {})
        if not strip_config:
            print(f"Предупреждение: {strip_name} не найден в конфигурации")
            continue

        length = strip_config.get("length", 30)
        pin = STRIP_PINS.get(strip_name)
        if pin is None:
            print(f"Ошибка: не указан пин для {strip_name}")
            continue

        # Канал: GPIO18 → 0, GPIO13 → 1
        channel = 0 if pin == 18 else 1

        strip = Adafruit_NeoPixel(
            length,
            pin,
            LED_FREQ_HZ,
            LED_DMA,
            LED_INVERT,
            LED_BRIGHTNESS,
            channel
        )
        strip.begin()
        strips[strip_name] = strip

        # Применяем начальные настройки
        apply_light_settings(strip_name)

    set_connection_status(False)
    build_device_mappings()

    # --- НОВОЕ: Инициализация PCF8575 (только для сенсоров) ---
    try:
        pcf = PCF8575(I2C_PORT, PCF_ADDRESS)
        # Устанавливаем все пины PCF как входы (для сенсоров)
        # Это зависит от вашей конкретной схемы подключения сенсоров.
        # Некоторые сенсоры могут требовать подтяжку.
        # Для простых сенсоров без подтяжки можно оставить как есть или установить в True для подтяжки.
        # Предположим, сенсоры подключены с подтяжкой к VCC, и при срабатывании замыкают на GND.
        # Тогда на входе будет True (VCC), когда сенсор не сработал, и False (GND), когда сработал.
        # Мы можем установить пины как True, чтобы активировать подтяжку, если она нужна.
        # В библиотеке pcf8575 подтяжка активируется через запись 1 в пин.
        initial_state = [True] * 16 # Активируем подтяжку на всех пинах
        pcf.port = initial_state
        print("PCF8575 инициализирован (только для сенсоров).")
    except Exception as e:
        print(f"Ошибка инициализации PCF8575: {e}")
        return # Если PCF критичен, выходим

    # --- НОВОЕ: Инициализация PCA9685 ---
    try:
        pca_i2c = busio.I2C(board.SCL, board.SDA) # Используем стандартные пины SCL/SDA
        pca = PCA9685(pca_i2c, address=PCA_ADDRESS)
        pca.frequency = PCA_FREQUENCY
        # Инициализируем все каналы PCA9685 в 0%
        for channel in range(16):
            pca.channels[channel].duty_cycle = 0
        print(f"PCA9685 инициализирован по адресу 0x{PCA_ADDRESS:02X} с частотой {PCA_FREQUENCY} Гц.")
    except Exception as e:
        print(f"Ошибка инициализации PCA9685: {e}")
        pca = None
        pca_i2c = None
        return # Если PCA критичен, выходим, или можно продолжить без него, если PCF не критичен


    signal.signal(signal.SIGINT, cleanup_and_exit)
    signal.signal(signal.SIGTERM, cleanup_and_exit)

    poll_task = asyncio.create_task(poll_sensors_loop())

    while True:
        try:
            await send_via_websocket({"ping": "init"})
            if websocket:
                await listen_for_commands()
            else:
                await asyncio.sleep(5)
        except Exception as e:
            print(f"[MAIN LOOP ERROR] {e}")
            await asyncio.sleep(5)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('-c', '--clear', action='store_true', help='clear the display on exit (deprecated)')
    args = parser.parse_args()

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        cleanup_and_exit()
    except Exception as e:
        print(f"Необработанная ошибка: {e}")
        turn_off_all()
        exit(1)