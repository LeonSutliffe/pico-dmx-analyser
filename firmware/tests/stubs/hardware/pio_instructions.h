#pragma once
enum pio_src_dest { pio_pins, pio_x, pio_y, pio_null, pio_isr };
uint16_t pio_encode_mov_not(pio_src_dest, pio_src_dest); uint16_t pio_encode_mov(pio_src_dest, pio_src_dest);
uint16_t pio_encode_jmp_pin(uint); uint16_t pio_encode_jmp_x_dec(uint); uint16_t pio_encode_jmp(uint); uint16_t pio_encode_push(bool,bool);
uint16_t pio_encode_out(pio_src_dest, uint);
