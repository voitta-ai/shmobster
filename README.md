# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/voitta-ai/shmobster/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                       |    Stmts |     Miss |   Cover |   Missing |
|--------------------------- | -------: | -------: | ------: | --------: |
| shmobster/\_\_init\_\_.py  |       18 |        3 |     83% | 38-39, 43 |
| shmobster/admin\_tools.py  |      168 |       14 |     92% |271, 307, 398, 410, 428-430, 489, 507-508, 510-511, 528-529 |
| shmobster/announce.py      |       25 |        0 |    100% |           |
| shmobster/approvals.py     |      189 |       45 |     76% |185, 257, 280-287, 301-305, 346-352, 384, 412-427, 436-440, 470-485 |
| shmobster/attachments.py   |      175 |      132 |     25% |66-67, 77-90, 137-146, 163-169, 175-177, 185-190, 198-236, 250-280, 286-289, 296-302, 324-362 |
| shmobster/codex\_llm.py    |      177 |      140 |     21% |97-99, 106-122, 130-136, 144-157, 164-174, 184-201, 212-241, 248-262, 272-302, 310-321, 331-385 |
| shmobster/config.py        |      212 |       36 |     83% |105-118, 150-151, 160, 201, 288-297, 299, 382-383, 435-438, 457, 461, 472, 486, 491 |
| shmobster/cost.py          |       67 |       10 |     85% |29, 72-73, 79-85, 130-131 |
| shmobster/diag.py          |       34 |        4 |     88% |48-50, 67-68 |
| shmobster/gateway\_app.py  |     1192 |     1192 |      0% |   26-1963 |
| shmobster/gateway\_text.py |      113 |      113 |      0% |    12-170 |
| shmobster/gitcfg.py        |       30 |        5 |     83% |59-60, 74, 76, 79 |
| shmobster/gitstate.py      |      123 |       25 |     80% |46-47, 68-69, 93-94, 119, 125, 128, 148-150, 154, 160, 177-178, 187, 190, 193, 200, 203, 215, 219, 222, 224 |
| shmobster/grant.py         |     1406 |      535 |     62% |74, 78, 82, 84, 86, 90, 92, 239-246, 261-268, 295-296, 301, 339-395, 401-411, 417-419, 443-478, 534-540, 549-552, 615-623, 729-730, 732, 734-738, 740-748, 785-786, 1021-1032, 1036-1038, 1052, 1054, 1066, 1087-1090, 1114, 1169, 1222-1224, 1231-1232, 1239-1246, 1276, 1279, 1284, 1287, 1289, 1300, 1355-1361, 1371-1404, 1435-1453, 1467, 1489, 1505, 1507, 1527, 1538, 1542, 1544, 1565, 1570, 1573-1576, 1578, 1580, 1602, 1617, 1621, 1623, 1628, 1663, 1667-1669, 1680, 1690, 1727, 1729, 1734-1739, 1741, 1747, 1758, 1763, 1767, 1777, 1806, 1808, 1815, 1821, 1823, 1834, 1836, 1864, 1896-1899, 1920-1931, 1987-1988, 2008, 2016, 2072-2075, 2090, 2093, 2098, 2116-2119, 2140, 2168, 2219, 2244, 2250, 2253, 2260-2261, 2317-2321, 2326-2423, 2431-2477, 2502-2516, 2533-2544, 2553-2558, 2585, 2592, 2596, 2620, 2624-2640, 2655, 2661, 2664, 2674-2675, 2678, 2691, 2697-2701, 2710-2727, 2742 |
| shmobster/handler.py       |      195 |       34 |     83% |31-35, 53-58, 84, 202, 205, 254, 260, 327, 336, 343, 348, 354, 390-393, 411-412, 425, 427, 431, 436, 443, 454-455, 463, 468 |
| shmobster/identity.py      |       94 |       20 |     79% |28-29, 39-40, 120, 141, 157, 174-188, 205-207 |
| shmobster/images.py        |      374 |      374 |      0% |    21-588 |
| shmobster/learning.py      |      293 |       48 |     84% |131, 199-202, 232-233, 316-317, 337-340, 395, 404, 425-430, 433-436, 445-454, 466, 498, 516, 537-540, 570-572, 638-642, 654 |
| shmobster/llm.py           |      427 |      203 |     52% |184-190, 202-217, 234, 340-345, 385-386, 416-418, 434-436, 454, 456, 460-462, 470-494, 499-500, 513-527, 531-571, 584-586, 590-624, 635, 638, 644, 648-649, 654-655, 662-665, 700, 720, 763-775, 788-816, 831-853, 857-858 |
| shmobster/logsetup.py      |       36 |        3 |     92% |95-96, 116 |
| shmobster/mcp.py           |      120 |       30 |     75% |73-74, 94, 99-102, 106-108, 134-135, 150, 158-159, 168-169, 180-181, 219-220, 230-232, 240-247 |
| shmobster/mcp\_client.py   |       76 |       62 |     18% |34-45, 49-70, 74-81, 87-92, 98-102, 108-118, 122-129 |
| shmobster/memory.py        |       51 |        3 |     94% |     89-91 |
| shmobster/policy.py        |      637 |      103 |     84% |58-67, 104-105, 121, 127, 130, 133-134, 145-146, 240, 246, 248, 250, 265, 271, 299, 304, 306-307, 318, 330, 333-337, 339-352, 361, 372, 415, 438, 456, 467, 475, 502-503, 523-524, 558-559, 580-582, 595, 616, 620, 687, 690, 699-700, 710-717, 725-726, 746, 750, 756, 773-784, 797, 810, 935-936, 1002-1004, 1093, 1120, 1156 |
| shmobster/projectdocs.py   |       90 |       17 |     81% |56-57, 96-103, 114, 156, 158, 163-165, 169 |
| shmobster/proposals.py     |       98 |       12 |     88% |60-63, 102, 111-115, 148, 152 |
| shmobster/redact.py        |       67 |        7 |     90% |48, 54, 62, 69-70, 85, 141 |
| shmobster/sandbox.py       |      125 |       17 |     86% |130-137, 171, 223, 228, 237, 297, 375, 397-399 |
| shmobster/skills.py        |      169 |       38 |     78% |39-41, 51-52, 55-56, 59-61, 63-64, 74-75, 83-84, 92-93, 97, 100, 103, 221-224, 228-235, 260-280, 295-296, 298, 334 |
| shmobster/slack\_app.py    |      432 |      432 |      0% |     6-975 |
| shmobster/slack\_blocks.py |      110 |       17 |     85% |42, 44, 46, 63-65, 131-132, 262-268, 323-327 |
| shmobster/slack\_tools.py  |       93 |       11 |     88% |105, 110-111, 122, 177, 186, 204, 218, 224-226 |
| shmobster/spine.py         |       17 |        1 |     94% |        33 |
| shmobster/state.py         |       99 |       23 |     77% |68-73, 75-79, 99-101, 130-135, 151-152, 164-165, 173-175 |
| shmobster/surface.py       |       67 |       21 |     69% |27, 37, 40, 47, 54-55, 78, 101-111, 114-118 |
| shmobster/tools.py         |      258 |      122 |     53% |172-195, 205-276, 423, 553, 568, 625, 628, 630, 632, 636, 664-722 |
| shmobster/trajectory.py    |      126 |       19 |     85% |107-108, 158-159, 211, 219-221, 248-249, 260, 266-267, 270-271, 285-288 |
| shmobster/watchdog.py      |      128 |       83 |     35% |78-84, 104-105, 151-269, 277-293 |
| shmobster/web.py           |      207 |      111 |     46% |106-107, 111-115, 123-127, 143-147, 150-151, 154, 157-161, 164-168, 172-175, 185-199, 206-208, 211, 219-221, 224-226, 231-233, 236, 246-250, 253, 262, 282, 289-337 |
| shmobster/yolt\_gate.py    |       74 |       17 |     77% |69-70, 77-78, 123-136, 197-199 |
| **TOTAL**                  | **8392** | **4082** | **51%** |           |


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