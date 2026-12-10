# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/voitta-ai/shmobster/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                        |    Stmts |     Miss |   Cover |   Missing |
|---------------------------- | -------: | -------: | ------: | --------: |
| shmobster/\_\_init\_\_.py   |       18 |        3 |     83% | 38-39, 43 |
| shmobster/admin\_tools.py   |      190 |       15 |     92% |229, 309, 345, 438, 450, 469-471, 535, 556-557, 559-560, 577-578 |
| shmobster/announce.py       |       25 |        0 |    100% |           |
| shmobster/approvals.py      |      227 |       34 |     85% |127, 225, 325, 349-356, 379-383, 479, 511, 518, 531-535, 565-580, 636-638 |
| shmobster/attachments.py    |      192 |      148 |     23% |66-67, 77-90, 150-160, 167-176, 193-199, 205-207, 215-220, 228-266, 280-310, 316-319, 326-332, 354-402 |
| shmobster/codex\_llm.py     |      177 |      140 |     21% |97-99, 106-122, 130-136, 144-157, 164-174, 184-201, 212-241, 248-262, 272-302, 310-321, 331-385 |
| shmobster/config.py         |      229 |       38 |     83% |105-118, 150-151, 160, 205, 292-301, 303, 416-417, 469-472, 491, 498, 504, 507, 518, 532, 537 |
| shmobster/cost.py           |      109 |       47 |     57% |29, 75-76, 87-105, 111-117, 163-185, 192-193 |
| shmobster/diag.py           |       34 |        4 |     88% |48-50, 67-68 |
| shmobster/gateway\_app.py   |     1444 |     1123 |     22% |82-88, 96, 104-109, 115-127, 145-146, 151-153, 157-169, 174-183, 189-191, 195-200, 206, 261-262, 267, 269, 276, 279, 283, 285, 288-295, 346-347, 355, 358-375, 379-382, 385-399, 406-414, 417-437, 440-441, 491-508, 541-573, 613-614, 620-638, 645-681, 689-695, 703-714, 720-760, 766-775, 780-807, 824-877, 883-900, 914-933, 990, 994-996, 1003-1005, 1012-1015, 1063-1065, 1074-1075, 1092-1138, 1147-1180, 1190, 1194-1201, 1212-1218, 1229-1241, 1251-1271, 1281-1290, 1296-1301, 1320-1374, 1379-1383, 1388-1411, 1417-1428, 1453-1536, 1542-1545, 1549-1552, 1556-1562, 1571-1574, 1580-1594, 1600-1606, 1614-1621, 1625-1673, 1678-1700, 1706-1727, 1741, 1768, 1778-1785, 1790-1820, 1824-1827, 1835-1850, 1867-1871, 1882-1892, 1897-1898, 1907-1918, 1922-1928, 1952-1953, 1958-1961, 1967-1979, 1985-1992, 2010-2011, 2016-2044, 2051-2055, 2060-2062, 2066-2068, 2079-2097, 2108-2118, 2123-2159, 2165-2168, 2175-2188, 2197-2260, 2266-2290, 2298-2309, 2314-2325, 2335-2345, 2349-2350, 2355-2365 |
| shmobster/gateway\_text.py  |      113 |       45 |     60% |55-56, 62-79, 89-90, 92, 94-97, 100-103, 118, 122-127, 142-144, 151-153, 160-162 |
| shmobster/gitcfg.py         |       30 |        5 |     83% |62-63, 77, 79, 82 |
| shmobster/gitstate.py       |      123 |       25 |     80% |46-47, 68-69, 93-94, 119, 125, 128, 148-150, 154, 160, 177-178, 187, 190, 193, 200, 203, 215, 219, 222, 224 |
| shmobster/grant.py          |     1536 |      611 |     60% |74, 78, 82, 84, 86, 90, 92, 261-268, 283-290, 317-318, 323, 361-417, 423-433, 439-441, 465-500, 556-562, 571-574, 637-645, 751-752, 754, 756-760, 762-770, 807-818, 826-827, 1062-1073, 1077-1079, 1093, 1095, 1107, 1128-1131, 1155, 1162, 1183-1221, 1267, 1320-1322, 1329-1330, 1337-1344, 1374, 1377, 1382, 1385, 1387, 1398, 1453-1459, 1469-1502, 1533-1551, 1565, 1587, 1603, 1605, 1625, 1636, 1640, 1642, 1663, 1668, 1671-1674, 1676, 1678, 1700, 1715, 1719, 1721, 1726, 1761, 1765-1767, 1778, 1788, 1825, 1827, 1832-1837, 1839, 1845, 1856, 1861, 1865, 1875, 1904, 1906, 1913, 1919, 1921, 1932, 1934, 1962, 1997-2000, 2021-2032, 2088-2089, 2109, 2117, 2173-2176, 2191, 2194, 2199, 2217-2220, 2241, 2269, 2320, 2324, 2367, 2378, 2382, 2407, 2413, 2416, 2423-2424, 2473-2480, 2499-2500, 2509-2525, 2529-2533, 2538-2635, 2643-2689, 2714-2728, 2745-2756, 2765-2770, 2797, 2804, 2808, 2832, 2836-2852, 2867, 2873, 2876, 2886-2887, 2890, 2903, 2909-2913, 2922-2939, 2954 |
| shmobster/handler.py        |      225 |       49 |     78% |31-35, 53-58, 99, 221, 224, 292, 298, 304, 374, 383, 390, 395, 401, 439-442, 446-447, 450, 466-467, 479, 486-488, 490, 494, 499, 506, 517-518, 526, 531, 542-552 |
| shmobster/identity.py       |       94 |       19 |     80% |28-29, 39-40, 120, 141, 174-188, 205-207 |
| shmobster/images.py         |      393 |      344 |     12% |51, 60-62, 66-71, 159-162, 166-173, 183-198, 207-236, 240-242, 248, 254-267, 271-278, 284-290, 298-327, 335-431, 437-442, 447-458, 463-509, 514-587, 593-598, 603-608 |
| shmobster/learning.py       |      293 |       48 |     84% |131, 199-202, 232-233, 316-317, 337-340, 395, 404, 425-430, 433-436, 445-454, 466, 498, 516, 537-540, 570-572, 638-642, 654 |
| shmobster/llm.py            |      443 |      216 |     51% |184-190, 202-217, 234, 340-345, 385-386, 416-418, 434-436, 454, 456, 460-462, 470-494, 499-500, 513-527, 531-571, 584-586, 590-624, 635, 638, 644, 648-649, 654-655, 662-665, 700, 711, 734, 777-789, 802-830, 845-867, 873-875, 880-893, 897-898 |
| shmobster/logsetup.py       |       36 |        3 |     92% |95-96, 116 |
| shmobster/mcp.py            |      121 |       30 |     75% |73-74, 94, 99-102, 106-108, 134-135, 150, 158-159, 168-169, 180-181, 222-223, 233-235, 243-250 |
| shmobster/mcp\_client.py    |       76 |       62 |     18% |34-45, 49-70, 74-81, 87-92, 98-102, 108-118, 122-129 |
| shmobster/memory.py         |       51 |        3 |     94% |     89-91 |
| shmobster/peers.py          |      278 |      225 |     19% |88-94, 101-116, 121-126, 130-131, 135-140, 144-156, 161-168, 174-176, 181-193, 199-212, 218-222, 228-270, 278-307, 312-316, 320-338, 344-355, 365-375, 380-386, 419-438 |
| shmobster/policy.py         |      692 |      111 |     84% |58-67, 104-105, 121, 127, 130, 133-134, 145-146, 174, 239, 287, 293, 295, 297, 315, 321, 349, 354, 356-357, 368, 380, 383-387, 389-402, 411, 422, 465, 488, 506, 517, 525, 552-553, 573-574, 601-603, 606-615, 626-629, 657-658, 679-681, 694, 715, 719, 786, 789, 798-799, 824-825, 845, 849, 855, 872-883, 896, 909, 1034-1035, 1101-1103, 1192, 1219, 1255 |
| shmobster/projectdocs.py    |       90 |       17 |     81% |56-57, 96-103, 114, 156, 158, 163-165, 169 |
| shmobster/proposals.py      |       98 |       12 |     88% |60-63, 102, 111-115, 148, 152 |
| shmobster/redact.py         |       67 |        7 |     90% |48, 54, 62, 69-70, 85, 141 |
| shmobster/sandbox.py        |      128 |       17 |     87% |130-137, 171, 223, 228, 237, 297, 388, 410-412 |
| shmobster/skills.py         |      169 |       38 |     78% |39-41, 51-52, 55-56, 59-61, 63-64, 74-75, 83-84, 92-93, 97, 100, 103, 221-224, 228-235, 260-280, 295-296, 298, 334 |
| shmobster/slack\_app.py     |      522 |      522 |      0% |    6-1115 |
| shmobster/slack\_blocks.py  |      148 |       19 |     87% |42, 44, 46, 63-65, 131-132, 237-238, 344-350, 405-409 |
| shmobster/slack\_privacy.py |       39 |       17 |     56% |35-39, 41, 44, 46, 58, 65-70, 74-77 |
| shmobster/slack\_tools.py   |       96 |       12 |     88% |105, 110-111, 122, 177, 183, 189, 207, 221, 227-229 |
| shmobster/spend.py          |       93 |       62 |     33% |54-57, 68, 73-75, 81-94, 101-119, 139-149, 153, 159-161, 166-172, 178-184 |
| shmobster/spine.py          |       17 |        1 |     94% |        33 |
| shmobster/state.py          |       99 |       23 |     77% |68-73, 75-79, 99-101, 130-135, 151-152, 164-165, 173-175 |
| shmobster/surface.py        |       76 |       24 |     68% |27, 32-33, 43, 46, 53, 60-61, 91, 102, 117-127, 130-134 |
| shmobster/tools.py          |      285 |      125 |     56% |175-198, 208-285, 437, 538, 601-602, 627, 642, 699, 702, 704, 706, 710, 738-796 |
| shmobster/trajectory.py     |      126 |       19 |     85% |107-108, 158-159, 211, 219-221, 248-249, 260, 266-267, 270-271, 285-288 |
| shmobster/watchdog.py       |      128 |       83 |     35% |78-84, 104-105, 151-269, 277-293 |
| shmobster/web.py            |      207 |      111 |     46% |106-107, 111-115, 123-127, 143-147, 150-151, 154, 157-161, 164-168, 172-175, 185-199, 206-208, 211, 219-221, 224-226, 231-233, 236, 246-250, 253, 262, 282, 289-337 |
| shmobster/yolt\_gate.py     |       74 |       17 |     77% |69-70, 77-78, 123-136, 197-199 |
| **TOTAL**                   | **9611** | **4474** | **53%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/voitta-ai/shmobster/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/voitta-ai/shmobster/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/voitta-ai/shmobster/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/voitta-ai/shmobster/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fvoitta-ai%2Fshmobster%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/voitta-ai/shmobster/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.