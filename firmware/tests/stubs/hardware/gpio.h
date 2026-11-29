#pragma once
#include <Arduino.h>
enum { GPIO_DRIVE_STRENGTH_12MA, GPIO_OVERRIDE_INVERT, GPIO_OVERRIDE_NORMAL };
void gpio_init(uint); void gpio_put(uint,bool); void gpio_set_dir(uint,bool); void gpio_set_drive_strength(uint,int); void gpio_pull_up(uint); void gpio_set_inover(uint,int); void gpio_set_outover(uint,int);
