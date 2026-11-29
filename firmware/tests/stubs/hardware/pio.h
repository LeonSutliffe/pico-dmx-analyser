#pragma once
#include <Arduino.h>
typedef struct { const uint16_t *instructions; uint8_t length; int8_t origin; } pio_program_t;
struct smr { volatile uint32_t execctrl; }; struct pio_hw { volatile uint32_t fdebug; volatile uint32_t rxf[4]; volatile uint32_t txf[4]; smr sm[4]; };
#define PIO_SM0_EXECCTRL_EXEC_STALLED_BITS 0x80000000u
typedef pio_hw *PIO;
extern PIO pio0, pio1; typedef struct {int a;} pio_sm_config;
#define PIO_FDEBUG_RXSTALL_LSB 0
enum { PIO_FIFO_JOIN_RX, PIO_FIFO_JOIN_TX };
bool pio_can_add_program(PIO, const pio_program_t*); int pio_claim_unused_sm(PIO,bool); uint pio_add_program(PIO,const pio_program_t*);
pio_sm_config pio_get_default_sm_config(); void sm_config_set_wrap(pio_sm_config*,uint,uint); void sm_config_set_jmp_pin(pio_sm_config*,uint);
void sm_config_set_in_pins(pio_sm_config*,uint); void sm_config_set_in_shift(pio_sm_config*,bool,bool,uint); void sm_config_set_fifo_join(pio_sm_config*,int);
void sm_config_set_clkdiv(pio_sm_config*,float); void pio_sm_set_consecutive_pindirs(PIO,uint,uint,uint,bool); void pio_sm_init(PIO,uint,uint,const pio_sm_config*);
uint pio_get_dreq(PIO,uint,bool); void pio_sm_set_enabled(PIO,uint,bool);
void sm_config_set_out_pins(pio_sm_config*,uint,uint); void sm_config_set_out_shift(pio_sm_config*,bool,bool,uint);
void pio_sm_set_pins_with_mask(PIO,uint,uint32_t,uint32_t); void pio_sm_set_pindirs_with_mask(PIO,uint,uint32_t,uint32_t);
void pio_gpio_init(PIO,uint); bool pio_sm_is_tx_fifo_empty(PIO,uint); uint8_t pio_sm_get_pc(PIO,uint);
static inline void tight_loop_contents(){}
void pio_sm_clear_fifos(PIO,uint); void pio_sm_restart(PIO,uint); void pio_sm_exec(PIO,uint,uint); void pio_sm_put(PIO,uint,uint32_t);
