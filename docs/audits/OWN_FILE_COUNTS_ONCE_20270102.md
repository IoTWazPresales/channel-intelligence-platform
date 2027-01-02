# A distributor sale counts once: preview on `cip` (2 January 2027, 00:21 SAST)

Read only (`python -m scripts.correct_own_file_counting`, 19.8 s). Nothing was written on `cip`. BACKLOG-349.

- **Now:** units stored today.
- **Repeated rows:** units that were left out because of several rows with the same distributor, product, customer and day only the last one was stored (job 96, loaded before rows were added up).
- **Stop counting:** units of a combined file that an own file covers. They are kept as history.
- **Left:** now + repeated rows - stop counting.

Months in which nothing changes are left out; they are in the "all" lines.

## Kind of each loaded file

| Job | Kind | Distributor | File |
|---|---|---|---|
| 96 | combined | Brandhouse | RAW.xlsx |
| 96 | combined | Compuspeed | RAW.xlsx |
| 96 | combined | Dgstore | RAW.xlsx |
| 96 | combined | HV | RAW.xlsx |
| 96 | combined | Mustek | RAW.xlsx |
| 96 | combined | Pepkor | RAW.xlsx |
| 96 | combined | Pinnacle | RAW.xlsx |
| 96 | combined | Rectron | RAW.xlsx |
| 96 | combined | Redington | RAW.xlsx |
| 96 | combined | Superdist | RAW.xlsx |
| 96 | combined | Syntech | RAW.xlsx |
| 1670 | own | Pinnacle | Asus Sales and Inventory - 2026-10-12T095628.702.xlsx |
| 1716 | own | Mustek | Asus Consumer - 2024-2026 Sales Data.xlsx |
| 1738 | combined | Pinnacle | Pinnacle_sales_from_raw_report_matched_customers.xlsx |
| 1740 | combined | Mustek | Mustek_sales_from_raw_report_matched_customers.xlsx |
| 1742 | combined | Brandhouse | Others_sales_from_raw_report_matched_customers.xlsx |
| 1742 | combined | Compuspeed | Others_sales_from_raw_report_matched_customers.xlsx |
| 1742 | combined | HV | Others_sales_from_raw_report_matched_customers.xlsx |
| 1742 | combined | Rectron | Others_sales_from_raw_report_matched_customers.xlsx |
| 1742 | combined | Syntech | Others_sales_from_raw_report_matched_customers.xlsx |
| 1759 | own | Mustek | Pinnacle_and_Mustek_sales_W47_to_W51_matched_v2.xlsx |
| 1759 | own | Pinnacle | Pinnacle_and_Mustek_sales_W47_to_W51_matched_v2.xlsx |
| 1760 | own without customer names | Rectron | Rectron_sales_W47_to_W51_no_customer_names.xlsx |
| 1734 | no sales, no kind needed | — | Pinnacle_stock_2026-03-12_to_2026-12-02.xlsx |
| 1736 | no sales, no kind needed | — | Mustek_stock_2026-03-12_to_2026-12-08.xlsx |
| 1757 | no sales, no kind needed | — | Distributor_stock_from_mail_v2.xlsx |

## Compared with the count of the same product and the same day

Units of job 96 as stored today.

| | Mustek | Pinnacle |
|---|---:|---:|
| Combined units in job 96 | 57,499.85 | 68,358 |
| Same product and day, as in the request | 23,759 | 63,777 |
| Same product and day, counted again here | 24,567 | 64,642 |
| **The rule** | **27,804.5** | **67,969** |
| Product only in another own file (job 1759), still counting | 3,710.5 | 0 |
| Product in no own file, still counting | 25,984.85 | 389 |

The rule covers more because the combined file often books the same sale on another day than the own file: Mustek E1504GA-I382B1W, 1,152 units on 16 October 2025, in the own file on 15 October; X1605VA-I58512B1W, 720 units on 10 March 2025, own file 13 March; Pinnacle X515MA-C42G0W, 1,008 units on 17 March 2025, own file 18 March. The small difference between the two same-day counts was not traced.

**One example has no own sale near it:** Mustek M1502YA-58512S0W, 120 units on 31 July 2025, nothing in the own file within a week. The own file covers that day and that product, so the 120 units stop counting.

**Check of the repeated rows:** for the products that are in both files, January 2025 to May 2026, the combined file with its rows added up gives Mustek 42,321 and Pinnacle 90,378 units; the own files give 41,727 and 89,987. Without adding up it was 26,991.5 and 67,217.

## The two readings of "products"

A combined row gives way when **one** own file covers its day and holds its product. The other reading takes the products of all own files together. It would also stop 3,710.5 units of job 96 and 1,536 units of job 1740 at Mustek (and 285 and 23 returned units): business products that are only in job 1759, which starts on 16 November 2026. Nothing would replace them, because job 1716 holds consumer products only.

## Units, sales

| Distributor | Month | Now | Repeated rows | Stop counting | Left |
|---|---|---:|---:|---:|---:|
| Brandhouse | 2025-01 | 80 | 22 | 0 | 102 |
| Brandhouse | 2025-02 | 16 | 12 | 0 | 28 |
| Brandhouse | 2025-05 | 32 | 1 | 0 | 33 |
| Brandhouse | 2025-06 | 52 | 5 | 0 | 57 |
| Brandhouse | 2025-07 | 172 | 31 | 0 | 203 |
| Brandhouse | 2025-08 | 137 | 35 | 0 | 172 |
| Brandhouse | 2025-09 | 123 | 21 | 0 | 144 |
| Brandhouse | 2025-10 | 58 | 7 | 0 | 65 |
| Brandhouse | 2025-11 | 73 | 41 | 0 | 114 |
| Brandhouse | 2026-01 | 78 | 26 | 0 | 104 |
| Brandhouse | 2026-02 | 112 | 52 | 0 | 164 |
| Brandhouse | 2026-03 | 92 | 26 | 0 | 118 |
| Brandhouse | 2026-04 | 59 | 20 | 0 | 79 |
| Brandhouse | 2026-05 | 112 | 20 | 0 | 132 |
| Compuspeed | 2025-01 | 58 | 1 | 0 | 59 |
| Compuspeed | 2025-02 | 228 | 15 | 0 | 243 |
| Compuspeed | 2025-03 | 98 | 2 | 0 | 100 |
| Compuspeed | 2025-07 | 55 | 1 | 0 | 56 |
| Compuspeed | 2025-09 | 47 | 28 | 0 | 75 |
| Compuspeed | 2025-10 | 43 | 4 | 0 | 47 |
| Compuspeed | 2025-11 | 159 | 3 | 0 | 162 |
| Compuspeed | 2025-12 | 155 | 49 | 0 | 204 |
| Compuspeed | 2026-01 | 97 | 1 | 0 | 98 |
| Compuspeed | 2026-02 | 125 | 1 | 0 | 126 |
| Compuspeed | 2026-03 | 95 | 1 | 0 | 96 |
| Compuspeed | 2026-05 | 94 | 1 | 0 | 95 |
| Dgstore | 2025-05 | 60 | 20 | 0 | 80 |
| Dgstore | 2025-06 | 216 | 99 | 0 | 315 |
| Dgstore | 2025-07 | 50 | 1 | 0 | 51 |
| Dgstore | 2025-08 | 67 | 10 | 0 | 77 |
| Dgstore | 2025-09 | 89 | 11 | 0 | 100 |
| Dgstore | 2025-10 | 83 | 35 | 0 | 118 |
| Dgstore | 2025-11 | 132 | 32 | 0 | 164 |
| Dgstore | 2025-12 | 33 | 17 | 0 | 50 |
| Dgstore | 2026-01 | 35 | 88 | 0 | 123 |
| Dgstore | 2026-02 | 21 | 15 | 0 | 36 |
| HV | 2025-02 | 7 | 3 | 0 | 10 |
| HV | 2025-05 | 22 | 7 | 0 | 29 |
| Mustek | 2025-01 | 4,810 | 1,503 | 2,449 | 3,864 |
| Mustek | 2025-02 | 5,133 | 887 | 2,079 | 3,941 |
| Mustek | 2025-03 | 7,044 | 1,892 | 2,681 | 6,255 |
| Mustek | 2025-04 | 5,886 | 1,280 | 2,721 | 4,445 |
| Mustek | 2025-05 | 3,911 | 727 | 1,639 | 2,999 |
| Mustek | 2025-06 | 3,612 | 777 | 1,090 | 3,300 |
| Mustek | 2025-07 | 3,940 | 977 | 1,964 | 2,953 |
| Mustek | 2025-08 | 5,910 | 1,356 | 2,545 | 4,722 |
| Mustek | 2025-09 | 5,955 | 764 | 1,972 | 4,747 |
| Mustek | 2025-10 | 7,815 | 977 | 3,650 | 5,142 |
| Mustek | 2025-11 | 5,432 | 1,794 | 3,151 | 4,075 |
| Mustek | 2025-12 | 5,211 | 1,207 | 2,164 | 4,254 |
| Mustek | 2026-01 | 6,204 | 1,978 | 2,574 | 5,608 |
| Mustek | 2026-02 | 6,588 | 952 | 2,839 | 4,702 |
| Mustek | 2026-03 | 10,666 | 1,446 | 4,062 | 8,050 |
| Mustek | 2026-04 | 3,947 | 1,194 | 2,043 | 3,098 |
| Mustek | 2026-05 | 5,864 | 2,161 | 2,708 | 5,316 |
| Mustek | 2026-06 | 5,415 | 1,385 | 1,819 | 4,981 |
| Pepkor | 2025-01 | 495 | 243 | 0 | 738 |
| Pinnacle | 2025-01 | 12,246 | 1,528 | 6,533 | 7,241 |
| Pinnacle | 2025-02 | 8,411 | 2,928 | 5,218 | 6,121 |
| Pinnacle | 2025-03 | 13,963 | 3,305 | 8,493 | 8,775 |
| Pinnacle | 2025-04 | 6,240 | 475 | 2,899 | 3,816 |
| Pinnacle | 2025-05 | 8,351 | 525 | 4,154 | 4,722 |
| Pinnacle | 2025-06 | 14,701 | 1,265 | 7,345 | 8,621 |
| Pinnacle | 2025-07 | 6,798 | 1,147 | 3,837 | 4,108 |
| Pinnacle | 2025-08 | 7,091 | 457 | 3,619 | 3,929 |
| Pinnacle | 2025-09 | 10,337 | 494 | 4,800 | 6,031 |
| Pinnacle | 2025-10 | 10,584 | 3,501 | 5,839 | 8,246 |
| Pinnacle | 2025-11 | 6,057 | 745 | 3,265 | 3,537 |
| Pinnacle | 2025-12 | 18,885 | 1,875 | 10,047 | 10,713 |
| Pinnacle | 2026-01 | 12,596 | 666 | 6,042 | 7,220 |
| Pinnacle | 2026-02 | 10,116 | 1,056 | 4,766 | 6,406 |
| Pinnacle | 2026-03 | 12,713 | 1,738 | 6,733 | 7,718 |
| Pinnacle | 2026-04 | 10,138 | 186 | 4,392 | 5,932 |
| Pinnacle | 2026-05 | 5,054 | 1,620 | 3,057 | 3,617 |
| Pinnacle | 2026-06 | 6,191 | 38 | 477 | 5,752 |
| Rectron | 2025-01 | 2,211 | 302 | 0 | 2,513 |
| Rectron | 2025-02 | 2,141 | 649 | 0 | 2,790 |
| Rectron | 2025-03 | 1,692 | 386 | 0 | 2,078 |
| Rectron | 2025-04 | 1,758 | 768 | 0 | 2,526 |
| Rectron | 2025-05 | 2,819 | 403 | 0 | 3,222 |
| Rectron | 2025-06 | 2,534 | 318 | 0 | 2,852 |
| Rectron | 2025-07 | 2,389 | 408 | 0 | 2,797 |
| Rectron | 2025-08 | 2,516 | 295 | 0 | 2,811 |
| Rectron | 2025-09 | 2,587 | 181 | 0 | 2,768 |
| Rectron | 2025-10 | 4,320 | 653 | 0 | 4,973 |
| Rectron | 2025-11 | 3,662 | 284 | 0 | 3,946 |
| Rectron | 2025-12 | 1,988 | 297 | 0 | 2,285 |
| Rectron | 2026-01 | 2,147 | 298 | 0 | 2,445 |
| Rectron | 2026-02 | 3,329 | 519 | 0 | 3,848 |
| Rectron | 2026-03 | 3,798 | 386 | 0 | 4,184 |
| Rectron | 2026-04 | 3,219 | 219 | 0 | 3,438 |
| Rectron | 2026-05 | 3,087 | 452 | 0 | 3,539 |
| Rectron | 2026-06 | 2,098 | 42 | 0 | 2,140 |
| Syntech | 2026-02 | 82 | 4 | 0 | 86 |
| Syntech | 2026-05 | 119 | 30 | 0 | 149 |
| Brandhouse | all | 1,496 | 319 | 0 | 1,815 |
| Compuspeed | all | 2,284 | 107 | 0 | 2,391 |
| Dgstore | all | 802 | 328 | 0 | 1,130 |
| HV | all | 121 | 10 | 0 | 131 |
| Mustek | all | 132,281 | 23,257 | 44,150 | 111,388 |
| Pepkor | all | 495 | 243 | 0 | 738 |
| Pinnacle | all | 301,120 | 23,549 | 91,516 | 233,153 |
| Rectron | all | 61,293 | 6,860 | 0 | 68,153 |
| Redington | all | 266 | 0 | 0 | 266 |
| Syntech | all | 495 | 34 | 0 | 529 |

## Units, returns

| Distributor | Month | Now | Repeated rows | Stop counting | Left |
|---|---|---:|---:|---:|---:|
| Brandhouse | 2025-01 | 5 | 12 | 0 | 17 |
| Brandhouse | 2025-02 | 108 | 77 | 0 | 185 |
| Mustek | 2025-01 | 255 | 11 | 115 | 151 |
| Mustek | 2025-02 | 155 | 18 | 50 | 123 |
| Mustek | 2025-03 | 216 | 17 | 44 | 189 |
| Mustek | 2025-04 | 388 | 1 | 170 | 219 |
| Mustek | 2025-05 | 579 | 1 | 237 | 343 |
| Mustek | 2025-06 | 324 | 1 | 63 | 262 |
| Mustek | 2025-07 | 184 | 10 | 60 | 134 |
| Mustek | 2025-08 | 91 | 21 | 19 | 93 |
| Mustek | 2025-09 | 78 | 0 | 30 | 48 |
| Mustek | 2025-10 | 126 | 0 | 35 | 91 |
| Mustek | 2025-11 | 116 | 4 | 49 | 71 |
| Mustek | 2025-12 | 126 | 0 | 47 | 79 |
| Mustek | 2026-01 | 106 | 54 | 25 | 135 |
| Mustek | 2026-02 | 677 | 21 | 237 | 461 |
| Mustek | 2026-03 | 190 | 20 | 21 | 189 |
| Mustek | 2026-04 | 151 | 1 | 38 | 114 |
| Mustek | 2026-05 | 562 | 100 | 187 | 475 |
| Mustek | 2026-06 | 93 | 2 | 14 | 81 |
| Pinnacle | 2025-01 | 314 | 5 | 88 | 231 |
| Pinnacle | 2025-02 | 369 | 15 | 112 | 272 |
| Pinnacle | 2025-03 | 342 | 12 | 132 | 222 |
| Pinnacle | 2025-07 | 434 | 67 | 165 | 336 |
| Pinnacle | 2025-09 | 150 | 1 | 34 | 117 |
| Pinnacle | 2025-10 | 380 | 0 | 53 | 327 |
| Pinnacle | 2025-11 | 476 | 5 | 88 | 393 |
| Pinnacle | 2026-01 | 376 | 5 | 76 | 305 |
| Pinnacle | 2026-02 | 298 | 86 | 200 | 184 |
| Pinnacle | 2026-03 | 1,623 | 19 | 818 | 824 |
| Pinnacle | 2026-04 | 357 | 54 | 181 | 230 |
| Pinnacle | 2026-05 | 304 | 10 | 150 | 164 |
| Pinnacle | 2026-06 | 444 | 6 | 25 | 425 |
| Rectron | 2025-01 | 114 | 12 | 0 | 126 |
| Rectron | 2025-02 | 259 | 422 | 0 | 681 |
| Rectron | 2025-03 | 115 | 189 | 0 | 304 |
| Rectron | 2025-04 | 90 | 232 | 0 | 322 |
| Rectron | 2025-05 | 51 | 118 | 0 | 169 |
| Rectron | 2025-06 | 59 | 149 | 0 | 208 |
| Rectron | 2025-07 | 64 | 107 | 0 | 171 |
| Rectron | 2025-08 | 99 | 520 | 0 | 619 |
| Rectron | 2025-09 | 51 | 41 | 0 | 92 |
| Rectron | 2025-10 | 166 | 862 | 0 | 1,028 |
| Rectron | 2025-11 | 194 | 956 | 0 | 1,150 |
| Rectron | 2025-12 | 91 | 489 | 0 | 580 |
| Rectron | 2026-01 | 136 | 438 | 0 | 574 |
| Rectron | 2026-02 | 201 | 1,205 | 0 | 1,406 |
| Rectron | 2026-03 | 167 | 836 | 0 | 1,003 |
| Rectron | 2026-04 | 71 | 441 | 0 | 512 |
| Rectron | 2026-05 | 77 | 354 | 0 | 431 |
| Rectron | 2026-06 | 45 | 13 | 0 | 58 |
| Syntech | 2025-11 | 1 | 7 | 0 | 8 |
| Brandhouse | all | 131 | 89 | 0 | 220 |
| Compuspeed | all | 25 | 0 | 0 | 25 |
| Mustek | all | 5,322 | 282 | 1,441 | 4,163 |
| Pinnacle | all | 11,224 | 285 | 2,122 | 9,387 |
| Rectron | all | 3,039 | 7,384 | 0 | 10,423 |
| Syntech | all | 47 | 7 | 0 | 54 |

## Stock figures that were only the last of several lines

- Brandhouse: 69 figures, 2,891 units more
- Compuspeed: 14 figures, 319 units more
- Dgstore: 23 figures, 1,616 units more
- Mustek: 1419 figures, 100,766 units more
- Pinnacle: 2526 figures, 176,025 units more
- Rectron: 65 figures, 6,344 units more
