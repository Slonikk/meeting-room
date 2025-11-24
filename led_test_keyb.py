import time
from rpi_ws281x import *  # type: ignore
from pynput import keyboard # type: ignore

# Настройки LED-ленты
LED_COUNT      = 180
LED_PIN        = 18
LED_FREQ_HZ    = 800000
LED_DMA        = 10
LED_BRIGHTNESS = 65
LED_INVERT     = False
LED_CHANNEL    = 0

# Цикл цветов: красный → синий → зелёный → красный
COLOR_CYCLE = [
    (255, 0, 0),   # Красный
    (0, 0, 255),   # Синий
    (0, 255, 0),   # Зелёный
]

# Глобальные переменные
current_color_index = 0
brightness = LED_BRIGHTNESS
fade_steps = 30

# Инициализация ленты
strip = Adafruit_NeoPixel(LED_COUNT, LED_PIN, LED_FREQ_HZ, LED_DMA, LED_INVERT, brightness, LED_CHANNEL) # type: ignore
strip.begin()

# Устанавливает все пиксели в цвет (r, g, b)
def set_all_pixels(r, g, b):
    color = Color(r, g, b) # type: ignore
    for i in range(strip.numPixels()):
        strip.setPixelColor(i, color)
    strip.show()

# Плавная интерполяция между цветами
def interpolate_color(c1, c2, t):
    r = int(c1[0] + (c2[0] - c1[0]) * t)
    g = int(c1[1] + (c2[1] - c1[1]) * t)
    b = int(c1[2] + (c2[2] - c1[2]) * t)
    return (r, g, b)

# Плавное изменение цвета
def fade_to_color(new_color, steps=fade_steps):
    current_color = COLOR_CYCLE[current_color_index]
    for step in range(1, steps + 1):
        t = step / steps
        r, g, b = interpolate_color(current_color, new_color, t)
        set_all_pixels(r, g, b)
        time.sleep(0.03)  # Плавность перехода

# Изменение яркости
def change_brightness(delta):
    global brightness
    brightness = max(0, min(255, brightness + delta))
    strip.setBrightness(brightness)
    strip.show()
    print(f"Яркость: {brightness}")

# Обработка нажатий клавиш
def on_press(key):
    global current_color_index

    try:
        if key == keyboard.Key.up:
            change_brightness(10)
        elif key == keyboard.Key.down:
            change_brightness(-10)
        elif key == keyboard.Key.left:
            next_idx = (current_color_index + 1) % len(COLOR_CYCLE)
            print(f"Цвет: {COLOR_CYCLE[current_color_index]} → {COLOR_CYCLE[next_idx]}")
            fade_to_color(COLOR_CYCLE[next_idx])
            current_color_index = next_idx
        elif key == keyboard.Key.right:
            next_idx = (current_color_index - 1) % len(COLOR_CYCLE)
            print(f"Цвет: {COLOR_CYCLE[current_color_index]} → {COLOR_CYCLE[next_idx]}")
            fade_to_color(COLOR_CYCLE[next_idx])
            current_color_index = next_idx
    except Exception as e:
        print(f"Ошибка при обработке: {e}")

# Выход по Esc или Ctrl+C
def on_release(key):
    if key == keyboard.Key.esc:
        return False  # Останавливает слушатель

# === Запуск ===

# Устанавливаем начальный цвет (красный)
set_all_pixels(*COLOR_CYCLE[current_color_index])

print("Управление:")
print("  ↑ — увеличить яркость")
print("  ↓ — уменьшить яркость")
print("  ← — следующий цвет (красный → синий → зелёный)")
print("  → — предыдущий цвет (наоборот)")
print("  Esc — выход")
print("Начинаем слушать клавиши...")

# Запускаем слушатель клавиш
with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
    try:
        listener.join()  # Ждём событий
    except KeyboardInterrupt:
        print("\nПрервано пользователем.")
    finally:
        print("\nВыключение LED...")
        set_all_pixels(0, 0, 0)
