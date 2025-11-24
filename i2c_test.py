from smbus import SMBus # type: ignore
bus = SMBus(1)
data = bus.read_byte(0x20)
print("Read byte ", hex(data))
data = bus.read_byte_data(0x20, 0x00)
print("Read byte data ", hex(data))
data = bus.read_word_data(0x20, 0x00)
#print("Read word data", hex(data))
#data = bus.read_block_data(0x20, 0x00)
print("Read block data", hex(data))
data = bus.write_byte_data(0x20, 0x44, 0x00)

bus.close()
