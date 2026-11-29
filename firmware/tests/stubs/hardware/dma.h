#pragma once
#include <Arduino.h>
struct dch { volatile uint32_t write_addr, transfer_count; }; struct dmahw { dch ch[16]; }; extern dmahw *dma_hw;
typedef struct {int a;} dma_channel_config; enum { DMA_SIZE_32 };
int dma_claim_unused_channel(bool); dma_channel_config dma_channel_get_default_config(uint);
void channel_config_set_transfer_data_size(dma_channel_config*,int); void channel_config_set_read_increment(dma_channel_config*,bool);
void channel_config_set_write_increment(dma_channel_config*,bool); void channel_config_set_ring(dma_channel_config*,bool,uint);
void channel_config_set_dreq(dma_channel_config*,uint); void dma_channel_configure(uint,const dma_channel_config*,volatile void*,const volatile void*,uint,bool); void dma_channel_start(uint);
bool dma_channel_is_busy(uint); void dma_channel_set_read_addr(uint,const volatile void*,bool); void dma_channel_set_trans_count(uint,uint32_t,bool);
void dma_channel_abort(uint);
