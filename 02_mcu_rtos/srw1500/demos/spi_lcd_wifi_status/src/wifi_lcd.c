#include "wifi_lcd.h"

#ifdef CONFIG_LCD_DISPLAY_ENABLED

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "FreeRTOS.h"
#include "semphr.h"
#include "task.h"

#include "ST7789_lcd.h"
#include "gpio/gpio_lld.h"
#include "hardware_defs.h"
#include "registers/spim_registers.h"

/* Provided by ST7789_lcd.c and drivers/spi/source/cmsis_spi.c */
typedef enum {
    GPIO_LOW = 0,
    GPIO_HIGH = 1
} gpio_state_t;

extern void GPIO_WritePin_DC(gpio_state_t state);
extern int32_t spi_m_tx_blocking(const void *p_data, uint32_t num_items, uint32_t timeout);

/*
 * On SYN95312QDEV_P215 J10 (verified from high-res Sheet 7):
 *   pin 6 ("MOSI") = MCU_GPIO22 -> LCD DIN (MOSI) [U35 A2->B2 OUT]
 *   pin 8 ("SCK")  = MCU_GPIO23 -> LCD CLK (SCK)  [U35 A1->B1 OUT]
 *   pin 5 ("TCS")  = MCU_GPIO24 -> LCD CS         [U35 A3->B3 OUT]
 *   pin 4 ("RST")  = MCU_GPIO18 -> LCD RST        [U36 A1->B1 OUT]
 *   pin 3 ("D/C")  = MCU_GPIO19 -> LCD D/C        [U36 A2->B2 OUT]
 */
#define LCD_MOSI_GPIO_PIN MCU_GPIO22
#define LCD_SCK_GPIO_PIN  MCU_GPIO23
#define LCD_CS_GPIO_PIN   MCU_GPIO24

/* Dynamic screen dimensions (max 160) */
#define LCD_MAX_DIM 160
static uint16_t s_lcd_w = 160;
static uint16_t s_lcd_h = 128;
#define LCD_W s_lcd_w
#define LCD_H s_lcd_h

/* Colors (RGB565) */
#define RGB565(r, g, b) ((uint16_t)((((r) & 0xF8) << 8) | (((g) & 0xFC) << 3) | (((b) & 0xF8) >> 3)))
#define COLOR_BLACK     0x0000
#define COLOR_WHITE     0xFFFF
#define COLOR_RED       RGB565(255, 70, 70)
#define COLOR_GREEN     RGB565(50, 230, 90)
#define COLOR_YELLOW    RGB565(255, 210, 40)
#define COLOR_CYAN      RGB565(70, 210, 255)
#define COLOR_HEADER_BG RGB565(20, 60, 120)
#define COLOR_GRAY      RGB565(160, 170, 185)

static SemaphoreHandle_t s_lcd_mutex = NULL;
static bool s_lcd_ready = false;

static char s_last_status[24] = "DISCONNECTED";
static char s_last_ssid[33] = "-";
static char s_last_ip[20] = "0.0.0.0";
static char s_last_gw[20] = "0.0.0.0";

/* Line buffer for SPI writes (max 160 pixels * 2 bytes) */
static uint8_t s_line_buf[LCD_MAX_DIM * 2];

/* Standard 5x7 ASCII font (0x20..0x7E) */
static const uint8_t s_font5x7[][5] = {
    {0x00, 0x00, 0x00, 0x00, 0x00}, /* ' ' */
    {0x00, 0x00, 0x5F, 0x00, 0x00}, /* '!' */
    {0x00, 0x07, 0x00, 0x07, 0x00}, /* '"' */
    {0x14, 0x7F, 0x14, 0x7F, 0x14}, /* '#' */
    {0x24, 0x2A, 0x7F, 0x2A, 0x12}, /* '$' */
    {0x23, 0x13, 0x08, 0x64, 0x62}, /* '%' */
    {0x36, 0x49, 0x55, 0x22, 0x50}, /* '&' */
    {0x00, 0x05, 0x03, 0x00, 0x00}, /* ''' */
    {0x00, 0x1C, 0x22, 0x41, 0x00}, /* '(' */
    {0x00, 0x41, 0x22, 0x1C, 0x00}, /* ')' */
    {0x14, 0x08, 0x3E, 0x08, 0x14}, /* '*' */
    {0x08, 0x08, 0x3E, 0x08, 0x08}, /* '+' */
    {0x00, 0x50, 0x30, 0x00, 0x00}, /* ',' */
    {0x08, 0x08, 0x08, 0x08, 0x08}, /* '-' */
    {0x00, 0x60, 0x60, 0x00, 0x00}, /* '.' */
    {0x20, 0x10, 0x08, 0x04, 0x02}, /* '/' */
    {0x3E, 0x51, 0x49, 0x45, 0x3E}, /* '0' */
    {0x00, 0x42, 0x7F, 0x40, 0x00}, /* '1' */
    {0x42, 0x61, 0x51, 0x49, 0x46}, /* '2' */
    {0x21, 0x41, 0x45, 0x4B, 0x31}, /* '3' */
    {0x18, 0x14, 0x12, 0x7F, 0x10}, /* '4' */
    {0x27, 0x45, 0x45, 0x45, 0x39}, /* '5' */
    {0x3C, 0x4A, 0x49, 0x49, 0x30}, /* '6' */
    {0x01, 0x71, 0x09, 0x05, 0x03}, /* '7' */
    {0x36, 0x49, 0x49, 0x49, 0x36}, /* '8' */
    {0x06, 0x49, 0x49, 0x29, 0x1E}, /* '9' */
    {0x00, 0x36, 0x36, 0x00, 0x00}, /* ':' */
    {0x00, 0x56, 0x36, 0x00, 0x00}, /* ';' */
    {0x08, 0x14, 0x22, 0x41, 0x00}, /* '<' */
    {0x14, 0x14, 0x14, 0x14, 0x14}, /* '=' */
    {0x00, 0x41, 0x22, 0x14, 0x08}, /* '>' */
    {0x02, 0x01, 0x51, 0x09, 0x06}, /* '?' */
    {0x32, 0x49, 0x79, 0x41, 0x3E}, /* '@' */
    {0x7E, 0x11, 0x11, 0x11, 0x7E}, /* 'A' */
    {0x7F, 0x49, 0x49, 0x49, 0x36}, /* 'B' */
    {0x3E, 0x41, 0x41, 0x41, 0x22}, /* 'C' */
    {0x7F, 0x41, 0x41, 0x22, 0x1C}, /* 'D' */
    {0x7F, 0x49, 0x49, 0x49, 0x41}, /* 'E' */
    {0x7F, 0x09, 0x09, 0x09, 0x01}, /* 'F' */
    {0x3E, 0x41, 0x49, 0x49, 0x7A}, /* 'G' */
    {0x7F, 0x08, 0x08, 0x08, 0x7F}, /* 'H' */
    {0x00, 0x41, 0x7F, 0x41, 0x00}, /* 'I' */
    {0x20, 0x40, 0x41, 0x3F, 0x01}, /* 'J' */
    {0x7F, 0x08, 0x14, 0x22, 0x41}, /* 'K' */
    {0x7F, 0x40, 0x40, 0x40, 0x40}, /* 'L' */
    {0x7F, 0x02, 0x0C, 0x02, 0x7F}, /* 'M' */
    {0x7F, 0x04, 0x08, 0x10, 0x7F}, /* 'N' */
    {0x3E, 0x41, 0x41, 0x41, 0x3E}, /* 'O' */
    {0x7F, 0x09, 0x09, 0x09, 0x06}, /* 'P' */
    {0x3E, 0x41, 0x51, 0x21, 0x5E}, /* 'Q' */
    {0x7F, 0x09, 0x19, 0x29, 0x46}, /* 'R' */
    {0x46, 0x49, 0x49, 0x49, 0x31}, /* 'S' */
    {0x01, 0x01, 0x7F, 0x01, 0x01}, /* 'T' */
    {0x3F, 0x40, 0x40, 0x40, 0x3F}, /* 'U' */
    {0x1F, 0x20, 0x40, 0x20, 0x1F}, /* 'V' */
    {0x3F, 0x40, 0x38, 0x40, 0x3F}, /* 'W' */
    {0x63, 0x14, 0x08, 0x14, 0x63}, /* 'X' */
    {0x07, 0x08, 0x70, 0x08, 0x07}, /* 'Y' */
    {0x61, 0x51, 0x49, 0x45, 0x43}, /* 'Z' */
    {0x00, 0x7F, 0x41, 0x41, 0x00}, /* '[' */
    {0x02, 0x04, 0x08, 0x10, 0x20}, /* '\' */
    {0x00, 0x41, 0x41, 0x7F, 0x00}, /* ']' */
    {0x04, 0x02, 0x01, 0x02, 0x04}, /* '^' */
    {0x40, 0x40, 0x40, 0x40, 0x40}, /* '_' */
    {0x00, 0x01, 0x02, 0x04, 0x00}, /* '`' */
    {0x20, 0x54, 0x54, 0x54, 0x78}, /* 'a' */
    {0x7F, 0x48, 0x44, 0x44, 0x38}, /* 'b' */
    {0x38, 0x44, 0x44, 0x44, 0x20}, /* 'c' */
    {0x38, 0x44, 0x44, 0x48, 0x7F}, /* 'd' */
    {0x38, 0x54, 0x54, 0x54, 0x18}, /* 'e' */
    {0x08, 0x7E, 0x09, 0x01, 0x02}, /* 'f' */
    {0x0C, 0x52, 0x52, 0x52, 0x3E}, /* 'g' */
    {0x7F, 0x08, 0x04, 0x04, 0x78}, /* 'h' */
    {0x00, 0x44, 0x7D, 0x40, 0x00}, /* 'i' */
    {0x20, 0x40, 0x44, 0x3D, 0x00}, /* 'j' */
    {0x7F, 0x10, 0x28, 0x44, 0x00}, /* 'k' */
    {0x00, 0x41, 0x7F, 0x40, 0x00}, /* 'l' */
    {0x7C, 0x04, 0x18, 0x04, 0x78}, /* 'm' */
    {0x7C, 0x08, 0x04, 0x04, 0x78}, /* 'n' */
    {0x38, 0x44, 0x44, 0x44, 0x38}, /* 'o' */
    {0x7C, 0x14, 0x14, 0x14, 0x08}, /* 'p' */
    {0x08, 0x14, 0x14, 0x18, 0x7C}, /* 'q' */
    {0x7C, 0x08, 0x04, 0x04, 0x08}, /* 'r' */
    {0x48, 0x54, 0x54, 0x54, 0x20}, /* 's' */
    {0x04, 0x3F, 0x44, 0x40, 0x20}, /* 't' */
    {0x3C, 0x40, 0x40, 0x20, 0x7C}, /* 'u' */
    {0x1C, 0x20, 0x40, 0x20, 0x1C}, /* 'v' */
    {0x3C, 0x40, 0x30, 0x40, 0x3C}, /* 'w' */
    {0x44, 0x28, 0x10, 0x28, 0x44}, /* 'x' */
    {0x0C, 0x50, 0x50, 0x50, 0x3C}, /* 'y' */
    {0x44, 0x64, 0x54, 0x4C, 0x44}, /* 'z' */
    {0x00, 0x08, 0x36, 0x41, 0x00}, /* '{' */
    {0x00, 0x00, 0x7F, 0x00, 0x00}, /* '|' */
    {0x00, 0x41, 0x36, 0x08, 0x00}, /* '}' */
    {0x10, 0x08, 0x08, 0x10, 0x08}, /* '~' */
};

static inline void lcd_cs_low(void)
{
    gpio_lld_dr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_CS_GPIO_PIN, false);
}

static inline void lcd_cs_high(void)
{
    gpio_lld_dr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_CS_GPIO_PIN, true);
}

static inline void lcd_spi_delay(void)
{
    for (volatile int d = 0; d < 16; d++) {
        __NOP();
    }
}

static inline void lcd_spi_write_byte(uint8_t b)
{
    for (int i = 0; i < 8; i++) {
        gpio_lld_dr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_MOSI_GPIO_PIN, (b & 0x80U) != 0);
        lcd_spi_delay();
        gpio_lld_dr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_SCK_GPIO_PIN, true);
        lcd_spi_delay();
        gpio_lld_dr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_SCK_GPIO_PIN, false);
        lcd_spi_delay();
        b <<= 1;
    }
}

static inline void lcd_ensure_pins(void)
{
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, MCU_GPIO18, 0);
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, MCU_GPIO19, 0);
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, LCD_MOSI_GPIO_PIN, 0);
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, LCD_SCK_GPIO_PIN, 0);
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, LCD_CS_GPIO_PIN, 0);

    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, MCU_GPIO18, 1);
    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, MCU_GPIO19, 1);
    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_MOSI_GPIO_PIN, 1);
    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_SCK_GPIO_PIN, 1);
    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_CS_GPIO_PIN, 1);

    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_SDIO_DATA_2, 11);
    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_SDIO_DATA_3, 11);
    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_GPIO_2, 11);
    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_GPIO_3, 11);
    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_GPIO_4, 11);
}

static void lcd_cmd(uint8_t cmd)
{
    lcd_ensure_pins();
    GPIO_WritePin_DC(GPIO_LOW);
    lcd_spi_delay();
    lcd_cs_low();
    lcd_spi_delay();
    lcd_spi_write_byte(cmd);
    lcd_spi_delay();
    lcd_cs_high();
    lcd_spi_delay();
    GPIO_WritePin_DC(GPIO_HIGH);
}

static void lcd_data_byte(uint8_t data)
{
    lcd_ensure_pins();
    GPIO_WritePin_DC(GPIO_HIGH);
    lcd_spi_delay();
    lcd_cs_low();
    lcd_spi_delay();
    lcd_spi_write_byte(data);
    lcd_spi_delay();
    lcd_cs_high();
}

static void lcd_data_buf(const uint8_t *buf, size_t len)
{
    lcd_ensure_pins();
    GPIO_WritePin_DC(GPIO_HIGH);
    lcd_spi_delay();
    lcd_cs_low();
    lcd_spi_delay();
    for (size_t i = 0; i < len; i++) {
        lcd_spi_write_byte(buf[i]);
    }
    lcd_spi_delay();
    lcd_cs_high();
}

static void lcd_set_window(uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1)
{
    uint8_t buf[4];

    lcd_cmd(0x2A); /* CASET */
    buf[0] = (uint8_t)(x0 >> 8);
    buf[1] = (uint8_t)(x0 & 0xFF);
    buf[2] = (uint8_t)(x1 >> 8);
    buf[3] = (uint8_t)(x1 & 0xFF);
    lcd_data_buf(buf, 4);

    lcd_cmd(0x2B); /* RASET */
    buf[0] = (uint8_t)(y0 >> 8);
    buf[1] = (uint8_t)(y0 & 0xFF);
    buf[2] = (uint8_t)(y1 >> 8);
    buf[3] = (uint8_t)(y1 & 0xFF);
    lcd_data_buf(buf, 4);

    lcd_cmd(0x2C); /* RAMWR */
}

static void lcd_fill_rect(uint16_t x, uint16_t y, uint16_t w, uint16_t h, uint16_t color)
{
    if (x >= LCD_W || y >= LCD_H || w == 0 || h == 0) {
        return;
    }
    if (x + w > LCD_W) {
        w = LCD_W - x;
    }
    if (y + h > LCD_H) {
        h = LCD_H - y;
    }

    uint8_t hi = (uint8_t)(color >> 8);
    uint8_t lo = (uint8_t)(color & 0xFF);
    for (uint16_t i = 0; i < w; i++) {
        s_line_buf[i * 2] = hi;
        s_line_buf[i * 2 + 1] = lo;
    }

    lcd_set_window(x, y, x + w - 1, y + h - 1);
    GPIO_WritePin_DC(GPIO_HIGH);
    lcd_spi_delay();
    lcd_cs_low();
    lcd_spi_delay();
    for (uint16_t row = 0; row < h; row++) {
        for (size_t i = 0; i < (size_t)w * 2; i++) {
            lcd_spi_write_byte(s_line_buf[i]);
        }
    }
    lcd_spi_delay();
    lcd_cs_high();
}

static void lcd_draw_char(uint16_t x, uint16_t y, char c, uint16_t fg, uint16_t bg, uint8_t scale)
{
    if (c < 0x20 || c > 0x7E) {
        c = '?';
    }
    const uint8_t *glyph = s_font5x7[c - 0x20];
    uint16_t char_w = (uint16_t)(6 * scale);
    uint16_t char_h = (uint16_t)(8 * scale);

    if (x + char_w > LCD_W || y + char_h > LCD_H) {
        return;
    }

    lcd_set_window(x, y, x + char_w - 1, y + char_h - 1);
    GPIO_WritePin_DC(GPIO_HIGH);
    lcd_spi_delay();
    lcd_cs_low();
    lcd_spi_delay();

    for (uint8_t row = 0; row < 8; row++) {
        for (uint8_t sy = 0; sy < scale; sy++) {
            uint16_t idx = 0;
            for (uint8_t col = 0; col < 6; col++) {
                bool on = (col < 5) && ((glyph[col] >> row) & 0x01);
                uint16_t px = on ? fg : bg;
                uint8_t hi = (uint8_t)(px >> 8);
                uint8_t lo = (uint8_t)(px & 0xFF);
                for (uint8_t sx = 0; sx < scale; sx++) {
                    s_line_buf[idx++] = hi;
                    s_line_buf[idx++] = lo;
                }
            }
            for (uint16_t i = 0; i < idx; i++) {
                lcd_spi_write_byte(s_line_buf[i]);
            }
        }
    }
    lcd_spi_delay();
    lcd_cs_high();
}

static void lcd_draw_text(uint16_t x, uint16_t y, const char *str, uint16_t fg, uint16_t bg, uint8_t scale)
{
    if (!str) {
        return;
    }
    uint16_t step = (uint16_t)(6 * scale);
    while (*str && (x + step <= LCD_W)) {
        lcd_draw_char(x, y, *str++, fg, bg, scale);
        x += step;
    }
}

static void lcd_draw_text_padded(uint16_t x, uint16_t y, const char *str, uint16_t fg, uint16_t bg, uint8_t scale)
{
    uint16_t step = (uint16_t)(6 * scale);
    uint16_t cur_x = x;
    const char *p = str ? str : "";
    while (cur_x + step <= LCD_W) {
        char ch = (*p != '\0') ? *p++ : ' ';
        lcd_draw_char(cur_x, y, ch, fg, bg, scale);
        cur_x += step;
    }
}

void wifi_lcd_init(void)
{
    if (s_lcd_ready) {
        return;
    }

    if (s_lcd_mutex == NULL) {
        s_lcd_mutex = xSemaphoreCreateMutex();
    }

    ST7789_LCD_IO_Init();
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, LCD_MOSI_GPIO_PIN, 0);
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, LCD_SCK_GPIO_PIN, 0);
    gpio_lld_set_pimux(MEMMAP_GGC_BASE_ADDRESS, LCD_CS_GPIO_PIN, 0);
    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_MOSI_GPIO_PIN, 1);
    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_SCK_GPIO_PIN, 1);
    gpio_lld_ddr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_CS_GPIO_PIN, 1);
    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_GPIO_2, 11);
    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_GPIO_3, 11);
    gpio_lld_set_soc_pinmux(MEMMAP_GCI_BASE_ADDRESS, SOC_GPIO_4, 11);
    gpio_lld_dr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_SCK_GPIO_PIN, false);
    gpio_lld_dr_reg_write(MEMMAP_GPIO0_BASE_ADDRESS, LCD_MOSI_GPIO_PIN, false);
    lcd_cs_high();
    ST7789_Reset();

    /* ST7735S 128x160 initialization */
    lcd_cmd(0x01); /* SWRESET */
    vTaskDelay(pdMS_TO_TICKS(150));

    lcd_cmd(0x11); /* SLPOUT */
    vTaskDelay(pdMS_TO_TICKS(150));

    lcd_cmd(0xB1); /* FRMCTR1 */
    lcd_data_byte(0x01);
    lcd_data_byte(0x2C);
    lcd_data_byte(0x2D);

    lcd_cmd(0xB2); /* FRMCTR2 */
    lcd_data_byte(0x01);
    lcd_data_byte(0x2C);
    lcd_data_byte(0x2D);

    lcd_cmd(0xB3); /* FRMCTR3 */
    lcd_data_byte(0x01);
    lcd_data_byte(0x2C);
    lcd_data_byte(0x2D);
    lcd_data_byte(0x01);
    lcd_data_byte(0x2C);
    lcd_data_byte(0x2D);

    lcd_cmd(0xB4); /* INVCTR */
    lcd_data_byte(0x07);

    lcd_cmd(0xC0); /* PWCTR1 */
    lcd_data_byte(0xA2);
    lcd_data_byte(0x02);
    lcd_data_byte(0x84);

    lcd_cmd(0xC1); /* PWCTR2 */
    lcd_data_byte(0xC5);

    lcd_cmd(0xC2); /* PWCTR3 */
    lcd_data_byte(0x0A);
    lcd_data_byte(0x00);

    lcd_cmd(0xC3); /* PWCTR4 */
    lcd_data_byte(0x8A);
    lcd_data_byte(0x2A);

    lcd_cmd(0xC4); /* PWCTR5 */
    lcd_data_byte(0x8A);
    lcd_data_byte(0xEE);

    lcd_cmd(0xC5); /* VMCTR1 */
    lcd_data_byte(0x0E);

    lcd_cmd(0x20); /* INVOFF */

    lcd_cmd(0x36); /* MADCTL: Landscape 160x128 (MV | MY, RGB) */
    lcd_data_byte(0xA0);

    lcd_cmd(0x3A); /* COLMOD: 16-bit/pixel (RGB565) */
    lcd_data_byte(0x05);

    lcd_cmd(0x13); /* NORON */
    vTaskDelay(pdMS_TO_TICKS(10));

    lcd_cmd(0x29); /* DISPON */
    vTaskDelay(pdMS_TO_TICKS(100));

    ST7789_Enable_BL();

    lcd_fill_rect(0, 0, LCD_W, LCD_H, COLOR_BLACK);
    lcd_fill_rect(0, 0, LCD_W, 22, COLOR_HEADER_BG);
    lcd_draw_text(8, 7, "SRW1500 Wi-Fi", COLOR_WHITE, COLOR_HEADER_BG, 1);

    s_lcd_ready = true;
    wifi_lcd_set_status("DISCONNECTED", "-", "0.0.0.0", "0.0.0.0");
}

static void wifi_lcd_redraw_unlocked(void)
{
    lcd_fill_rect(0, 0, LCD_W, LCD_H, COLOR_BLACK);
    lcd_fill_rect(0, 0, LCD_W, 22, COLOR_HEADER_BG);
    lcd_draw_text(8, 7, "SRW1500 Wi-Fi", COLOR_WHITE, COLOR_HEADER_BG, 1);

    uint16_t status_color = COLOR_RED;
    if (strcmp(s_last_status, "CONNECTED") == 0) {
        status_color = COLOR_GREEN;
    } else if (strncmp(s_last_status, "CONNECTING", 10) == 0) {
        status_color = COLOR_YELLOW;
    }

    lcd_draw_text(6, 30, "STATUS:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(54, 30, s_last_status, status_color, COLOR_BLACK, 1);

    lcd_draw_text(6, 50, "SSID:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(6, 62, s_last_ssid, COLOR_CYAN, COLOR_BLACK, 1);

    lcd_draw_text(6, 82, "IP:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(30, 82, s_last_ip, COLOR_WHITE, COLOR_BLACK, 1);

    lcd_draw_text(6, 102, "GW:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(30, 102, s_last_gw, COLOR_WHITE, COLOR_BLACK, 1);
}

void wifi_lcd_set_status(const char *status, const char *ssid, const char *ip, const char *gw)
{
    if (!s_lcd_ready) {
        return;
    }

    if (s_lcd_mutex != NULL) {
        xSemaphoreTake(s_lcd_mutex, portMAX_DELAY);
    }

    snprintf(s_last_status, sizeof(s_last_status), "%s", status ? status : "-");
    snprintf(s_last_ssid, sizeof(s_last_ssid), "%s", ssid ? ssid : "-");
    snprintf(s_last_ip, sizeof(s_last_ip), "%s", ip ? ip : "0.0.0.0");
    snprintf(s_last_gw, sizeof(s_last_gw), "%s", gw ? gw : "0.0.0.0");

    uint16_t status_color = COLOR_RED;
    if (strcmp(s_last_status, "CONNECTED") == 0) {
        status_color = COLOR_GREEN;
    } else if (strncmp(s_last_status, "CONNECTING", 10) == 0) {
        status_color = COLOR_YELLOW;
    }

    lcd_draw_text(6, 30, "STATUS:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(54, 30, s_last_status, status_color, COLOR_BLACK, 1);

    lcd_draw_text(6, 50, "SSID:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(6, 62, s_last_ssid, COLOR_CYAN, COLOR_BLACK, 1);

    lcd_draw_text(6, 82, "IP:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(30, 82, s_last_ip, COLOR_WHITE, COLOR_BLACK, 1);

    lcd_draw_text(6, 102, "GW:", COLOR_GRAY, COLOR_BLACK, 1);
    lcd_draw_text_padded(30, 102, s_last_gw, COLOR_WHITE, COLOR_BLACK, 1);

    if (s_lcd_mutex != NULL) {
        xSemaphoreGive(s_lcd_mutex);
    }
}

int wifi_lcd_shell_cmd(int argc, char **argv)
{
    if (!s_lcd_ready) {
        wifi_lcd_init();
    }
    if (argc < 2) {
        printf("Usage: wifi lcd <color HEX | madctl HEX | inv 0|1 | colmod HEX | size W H | redraw>\n");
        return 0;
    }

    if (s_lcd_mutex != NULL) {
        xSemaphoreTake(s_lcd_mutex, portMAX_DELAY);
    }

    if (strcmp(argv[1], "color") == 0 && argc >= 3) {
        uint16_t c = (uint16_t)strtoul(argv[2], NULL, 16);
        lcd_fill_rect(0, 0, LCD_W, LCD_H, c);
        printf("[LCD] fill 0x%04X (%ux%u)\n", c, LCD_W, LCD_H);
    } else if (strcmp(argv[1], "madctl") == 0 && argc >= 3) {
        uint8_t v = (uint8_t)strtoul(argv[2], NULL, 16);
        lcd_cmd(0x36);
        lcd_data_byte(v);
        wifi_lcd_redraw_unlocked();
        printf("[LCD] MADCTL=0x%02X\n", v);
    } else if (strcmp(argv[1], "inv") == 0 && argc >= 3) {
        uint8_t v = (uint8_t)strtoul(argv[2], NULL, 0);
        lcd_cmd(v ? 0x21 : 0x20);
        printf("[LCD] INV=%u\n", v);
    } else if (strcmp(argv[1], "colmod") == 0 && argc >= 3) {
        uint8_t v = (uint8_t)strtoul(argv[2], NULL, 16);
        lcd_cmd(0x3A);
        lcd_data_byte(v);
        wifi_lcd_redraw_unlocked();
        printf("[LCD] COLMOD=0x%02X\n", v);
    } else if (strcmp(argv[1], "size") == 0 && argc >= 4) {
        uint16_t w = (uint16_t)strtoul(argv[2], NULL, 0);
        uint16_t h = (uint16_t)strtoul(argv[3], NULL, 0);
        if (w > 0 && w <= LCD_MAX_DIM && h > 0 && h <= LCD_MAX_DIM) {
            s_lcd_w = w;
            s_lcd_h = h;
            wifi_lcd_redraw_unlocked();
            printf("[LCD] size=%ux%u\n", s_lcd_w, s_lcd_h);
        }
    } else if (strcmp(argv[1], "redraw") == 0) {
        wifi_lcd_redraw_unlocked();
        printf("[LCD] redrawn\n");
    } else if (strcmp(argv[1], "reinit") == 0) {
        s_lcd_ready = false;
        if (s_lcd_mutex != NULL) {
            xSemaphoreGive(s_lcd_mutex);
        }
        wifi_lcd_init();
        printf("[LCD] reinitialized\n");
        return 0;
    } else {
        printf("Usage: wifi lcd <color HEX | madctl HEX | inv 0|1 | colmod HEX | size W H | redraw>\n");
    }

    if (s_lcd_mutex != NULL) {
        xSemaphoreGive(s_lcd_mutex);
    }
    return 0;
}

#else

void wifi_lcd_init(void) {}
void wifi_lcd_set_status(const char *status, const char *ssid, const char *ip, const char *gw)
{
    (void)status;
    (void)ssid;
    (void)ip;
    (void)gw;
}
int wifi_lcd_shell_cmd(int argc, char **argv)
{
    (void)argc;
    (void)argv;
    return 0;
}

#endif /* CONFIG_LCD_DISPLAY_ENABLED */
