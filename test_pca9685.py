import time
import board
import busio
from adafruit_pca9685 import PCA9685

# Инициализация шины I2C
i2c = busio.I2C(board.SCL, board.SDA)

# Создание объекта PCA9685
pca = PCA9685(i2c)

# Установка частоты ШИМ (обычно 50 Гц для сервоприводов, но можно изменить)
pca.frequency = 50

try:
    # Цикл по всем 8 каналам (0-7)
    for channel in range(16):
        print(f"Включаю канал {channel}")
        pca.channels[channel].duty_cycle = 0xFFFF  # Полностью включить канал (100% ШИМ)
        time.sleep(1)  # Пауза 1 секунда

    # Цикл по всем 8 каналам в обратном порядке для выключения
    for channel in range(16):
        print(f"Выключаю канал {channel}")
        pca.channels[channel].duty_cycle = 0x0000  # Полностью выключить канал (0% ШИМ)
        time.sleep(1)  # Пауза 1 секунда

finally:
    # Освобождение ресурсов (необязательно, но желательно)
    pca.deinit()
