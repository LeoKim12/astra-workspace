#ifndef WIFI_LCD_H
#define WIFI_LCD_H

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Initialize the 128x160 ST7735 SPI TFT LCD (160x128 landscape) and draw initial screen.
 */
void wifi_lcd_init(void);

/**
 * @brief Update the Wi-Fi status, SSID, IP, and Gateway displayed on the LCD.
 */
void wifi_lcd_set_status(const char *status, const char *ssid, const char *ip, const char *gw);

/**
 * @brief Shell command handler: wifi lcd <color|madctl|inv|colmod|size|redraw> ...
 */
int wifi_lcd_shell_cmd(int argc, char **argv);

#ifdef __cplusplus
}
#endif

#endif /* WIFI_LCD_H */
