import time
import asyncio
import websockets
import json
import threading
import signal
from rpi_ws281x import *
import argparse
import os

# Глобальные переменные
strip = None
connected = False  # Флаг подключения к WebSocket

# Читаем config.json
def load_config():
    config_path = "config.json"
    if not os.path.exists(config_path):
        print(f"Ошибка: файл {config_path} не найден.")
        return None
    try:
        with open(config_path, 'r') as f:
            config = json.load(f)
        return config
    except Exception as e:
        print(f"Ошибка чтения config.json: {e}")
        return None

# Загружаем конфиг при старте
config = load_config()
if config is None:
    raise RuntimeError("Не удалось загрузить config.json")

# Настройки ленты из конфига
LED_COUNT      = config["capabilities"]["light"]["length"]     # Количество светодиодов
LED_PIN        = 18      
LED_FREQ_HZ    = 800000  # LED signal frequency in hertz (usually 800khz)
LED_DMA        = 10      # DMA channel to use for generating a signal (try 10)
LED_BRIGHTNESS = 120     # Set to 0 for darkest and 255 for brightest
LED_INVERT     = False   # True to invert the signal (when using NPN transistor level shift)
LED_CHANNEL    = 0       # set to '1' for GPIOs 13, 19, 41, 45 or 53

# Узнаём, RGB или монохромная лента
IS_RGB = config["capabilities"]["light"].get("rgb", 1) == 1

# Список доступных команд в зависимости от типа ленты
AVAILABLE_COMMANDS = {
    "colorWipe": IS_RGB,
    "theaterChase": IS_RGB,
    "rainbow": IS_RGB,
    "rainbowCycle": IS_RGB,
    "theaterChaseRainbow": IS_RGB,
    "clear": True,
}

# Установка статуса подключения
def set_connection_status(connected_flag):
    global connected
    connected = connected_flag
    if connected:
        print("Установлен статус: подключено — лента зелёная")
        set_all_pixels(strip, Color(0, 255, 0))  # Зелёный
    else:
        print("Установлен статус: не подключено — лента красная")
        set_all_pixels(strip, Color(255, 0, 0))  # Красный

def set_all_pixels(strip, color):
    """Установить один цвет для всех пикселей."""
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, color)
    strip.show()

def colorWipe(strip, color, wait_ms=50):
    """Wipe color across display a pixel at a time."""
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, color)
        strip.show()
        time.sleep(wait_ms/1000.0)

def theaterChase(strip, color, wait_ms=50, iterations=10):
    """Movie theater light style chaser animation."""
    for j in range(iterations):
        for q in range(3):
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, color)
            strip.show()
            time.sleep(wait_ms/1000.0)
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, 0)

def wheel(pos):
    """Generate rainbow colors across 0-255 positions."""
    if pos < 85:
        return Color(pos * 3, 255 - pos * 3, 0)
    elif pos < 170:
        pos -= 85
        return Color(255 - pos * 3, 0, pos * 3)
    else:
        pos -= 170
        return Color(0, pos * 3, 255 - pos * 3)

def rainbow(strip, wait_ms=20, iterations=1):
    """Draw rainbow that fades across all pixels at once."""
    for j in range(256*iterations):
        for i in range(strip.numPixels()):
            strip.setPixelColor(i, wheel((i+j) & 255))
        strip.show()
        time.sleep(wait_ms/1000.0)

def rainbowCycle(strip, wait_ms=20, iterations=5):
    """Draw rainbow that uniformly distributes itself across all pixels."""
    for j in range(256*iterations):
        for i in range(strip.numPixels()):
            strip.setPixelColor(i, wheel((int(i * 256 / strip.numPixels()) + j) & 255))
        strip.show()
        time.sleep(wait_ms/1000.0)

def theaterChaseRainbow(strip, wait_ms=50):
    """Rainbow movie theater light style chaser animation."""
    for j in range(256):
        for q in range(3):
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, wheel((i+j) % 255))
            strip.show()
            time.sleep(wait_ms/1000.0)
            for i in range(0, strip.numPixels(), 3):
                if i+q < strip.numPixels():
                    strip.setPixelColor(i+q, 0)

def clear(strip):
    """Turn off all LEDs."""
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, Color(0,0,0))
    strip.show()

# Выполняет команду в отдельном потоке
def execute_command(command, data):
    global strip
    if command not in AVAILABLE_COMMANDS or not AVAILABLE_COMMANDS[command]:
        print(f"Команда {command} недоступна для монохромной ленты.")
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
        print(f"Ошибка при выполнении команды {command}: {e}")

# Обработчик WebSocket
async def listen_websocket():
    pc_id = str(config["pc"])
    uri = f"wss://kabina.cariot.ru?pc={pc_id}"
    print(f"Подключение к {uri}...")
    while True:
        try:
            async with websockets.connect(uri) as websocket:
                set_connection_status(True)
                print("Подключено к серверу")
                try:
                    async for message in websocket:
                        print("--- Новое сообщение ---")
                        print(f"Тип сообщения: {type(message)}")

                        if isinstance(message, str):
                            print(f"Строковое сообщение: {repr(message)}")
                            try:
                                data = json.loads(message)
                                # Извлекаем команду из поля "message"
                                msg_data = data.get("message", {})
                                command = msg_data.get("command")
                                print(f"Распарсено как JSON. Команда: {command}")
                                thread = threading.Thread(target=execute_command, args=(command, msg_data))
                                thread.start()
                            except json.JSONDecodeError as e:
                                print(f"Ошибка парсинга JSON: {e}")
                                continue
                        else:
                            # Это байты — попробуем декодировать и показать hex
                            try:
                                decoded_str = message.decode('utf-8')
                                print(f"Бинарное сообщение (декодировано как UTF-8): {repr(decoded_str)}")
                            except UnicodeDecodeError:
                                print(f"Бинарное сообщение (недекодируемое), hex: {message.hex()}")
                            except Exception as e:
                                print(f"Ошибка обработки бинарного сообщения: {e}")

                except websockets.exceptions.ConnectionClosed:
                    print("Соединение закрыто сервером. Переподключение через 3 сек...")
                    set_connection_status(False)
                    await asyncio.sleep(3)

        except Exception as e:
            print(f"Не удалось подключиться: {e}. Повтор через 5 сек...")
            set_connection_status(False)
            await asyncio.sleep(5)

# Функция для корректного завершения
def cleanup_and_exit(signum=None, frame=None):
    print("\nЗавершение работы...")
    if strip is not None:
        clear(strip)
        print("Лента выключена.")
    exit(0)

# Основная программа
if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('-c', '--clear', action='store_true', help='clear the display on exit (deprecated)')
    args = parser.parse_args()

    # Инициализация ленты
    strip = Adafruit_NeoPixel(LED_COUNT, LED_PIN, LED_FREQ_HZ, LED_DMA, LED_INVERT, LED_BRIGHTNESS, LED_CHANNEL)
    strip.begin()

    print('Нажмите Ctrl-C для выхода.')

    # При запуске — красный (ожидание подключения)
    set_connection_status(False)

    # Регистрируем обработчики сигналов для корректного завершения
    signal.signal(signal.SIGINT, cleanup_and_exit)
    signal.signal(signal.SIGTERM, cleanup_and_exit)

    try:
        asyncio.run(listen_websocket())
    except KeyboardInterrupt:
        cleanup_and_exit()
    except Exception as e:
        print(f"Необработанная ошибка: {e}")
        cleanup_and_exit()
