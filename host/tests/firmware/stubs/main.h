#ifndef TEST_MAIN_H
#define TEST_MAIN_H
#include <stdint.h>
typedef struct { int unused; } UART_HandleTypeDef;
#define HAL_MAX_DELAY UINT32_MAX
#define HAL_OK 0
#define DWM_RSTN_GPIO_Port 0
#define DWM_RSTN_Pin 1
#define SPI1_NCS_GPIO_Port 0
#define SPI1_NCS_Pin 2
#define DWM_IRQ_Pin 1
#define DWM_IRQ_GPIO_Port 0
#define DWM_IRQ_EXTI_IRQn 0
#define GPIO_PIN_RESET 0
#define GPIO_PIN_SET 1
#define __HAL_GPIO_EXTI_CLEAR_IT(pin) ((void)(pin))
#define UNUSED(x) ((void)(x))
uint32_t __get_PRIMASK(void);
uint32_t __get_IPSR(void);
void __disable_irq(void);
void __enable_irq(void);
uint32_t NVIC_GetEnableIRQ(int irq);
void HAL_NVIC_DisableIRQ(int irq);
void HAL_NVIC_EnableIRQ(int irq);
void HAL_NVIC_ClearPendingIRQ(int irq);
void HAL_GPIO_WritePin(int port, int pin, int state);
int HAL_GPIO_ReadPin(int port, int pin);
void HAL_Delay(uint32_t ms);
uint32_t HAL_GetTick(void);
int HAL_UART_Transmit(UART_HandleTypeDef *uart, uint8_t *buf, uint16_t len, uint32_t timeout);
uint32_t HAL_GetUIDw0(void);
uint32_t HAL_GetUIDw1(void);
uint32_t HAL_GetUIDw2(void);
typedef struct { uint32_t VAL; } SysTick_Type;
extern SysTick_Type *SysTick;
extern uint32_t SystemCoreClock;
typedef struct { uint32_t DEMCR; } CoreDebug_Type;
typedef struct { uint32_t CTRL; uint32_t CYCCNT; } DWT_Type;
extern CoreDebug_Type *CoreDebug;
extern DWT_Type *DWT;
#define CoreDebug_DEMCR_TRCENA_Msk 0x01000000u
#define DWT_CTRL_CYCCNTENA_Msk 1u
#endif
