# Repository Coverage

[Full report](https://htmlpreview.github.io/?https://github.com/dahlb/ha_blueair/blob/python-coverage-comment-action-data/htmlcov/index.html)

| Name                                                       |    Stmts |     Miss |   Branch |   BrPart |   Cover |   Missing |
|----------------------------------------------------------- | -------: | -------: | -------: | -------: | ------: | --------: |
| custom\_components/ha\_blueair/\_\_init\_\_.py             |      304 |        0 |       70 |        4 |     99% |192-\>exit, 374-\>376, 398-\>400, 670-\>681 |
| custom\_components/ha\_blueair/binary\_sensor.py           |       31 |        0 |        0 |        0 |    100% |           |
| custom\_components/ha\_blueair/climate.py                  |      361 |        0 |      122 |        5 |     99% |334-\>exit, 467-\>470, 511-\>exit, 564-\>567, 586-\>591 |
| custom\_components/ha\_blueair/cloud\_region.py            |       13 |        0 |        2 |        0 |    100% |           |
| custom\_components/ha\_blueair/config\_flow.py             |      105 |        0 |       18 |        0 |    100% |           |
| custom\_components/ha\_blueair/const.py                    |       46 |        0 |        0 |        0 |    100% |           |
| custom\_components/ha\_blueair/coordinator.py              |      245 |        1 |        8 |        1 |     99% |157-\>159, 250 |
| custom\_components/ha\_blueair/coordinator\_device.py      |      213 |        0 |       24 |        0 |    100% |           |
| custom\_components/ha\_blueair/coordinator\_device\_aws.py |      286 |        1 |       26 |        1 |     99% |       197 |
| custom\_components/ha\_blueair/diagnostics.py              |       50 |        0 |       18 |        2 |     97% |72-\>77, 87-\>120 |
| custom\_components/ha\_blueair/entity.py                   |       45 |        0 |        6 |        0 |    100% |           |
| custom\_components/ha\_blueair/fan.py                      |      267 |        1 |      100 |        3 |     99% |520-\>exit, 647-\>exit, 709 |
| custom\_components/ha\_blueair/humidifier.py               |      172 |        0 |       52 |        1 |     99% |222-\>exit |
| custom\_components/ha\_blueair/light.py                    |      107 |        0 |       18 |        3 |     98% |94-\>96, 138-\>140, 182-\>184 |
| custom\_components/ha\_blueair/mqtt\_mapping.py            |        9 |        0 |        4 |        0 |    100% |           |
| custom\_components/ha\_blueair/repairs.py                  |       47 |        0 |        6 |        1 |     98% |   96-\>99 |
| custom\_components/ha\_blueair/sensor.py                   |      102 |        0 |       10 |        0 |    100% |           |
| custom\_components/ha\_blueair/switch.py                   |       37 |        0 |        0 |        0 |    100% |           |
| **TOTAL**                                                  | **2440** |    **3** |  **484** |   **21** | **99%** |           |


## Setup coverage badge

Below are examples of the badges you can use in your main branch `README` file.

### Direct image

[![Coverage badge](https://raw.githubusercontent.com/dahlb/ha_blueair/python-coverage-comment-action-data/badge.svg)](https://htmlpreview.github.io/?https://github.com/dahlb/ha_blueair/blob/python-coverage-comment-action-data/htmlcov/index.html)

This is the one to use if your repository is private or if you don't want to customize anything.

### [Shields.io](https://shields.io) Json Endpoint

[![Coverage badge](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/dahlb/ha_blueair/python-coverage-comment-action-data/endpoint.json)](https://htmlpreview.github.io/?https://github.com/dahlb/ha_blueair/blob/python-coverage-comment-action-data/htmlcov/index.html)

Using this one will allow you to [customize](https://shields.io/endpoint) the look of your badge.
It won't work with private repositories. It won't be refreshed more than once per five minutes.

### [Shields.io](https://shields.io) Dynamic Badge

[![Coverage badge](https://img.shields.io/badge/dynamic/json?color=brightgreen&label=coverage&query=%24.message&url=https%3A%2F%2Fraw.githubusercontent.com%2Fdahlb%2Fha_blueair%2Fpython-coverage-comment-action-data%2Fendpoint.json)](https://htmlpreview.github.io/?https://github.com/dahlb/ha_blueair/blob/python-coverage-comment-action-data/htmlcov/index.html)

This one will always be the same color. It won't work for private repos. I'm not even sure why we included it.

## What is that?

This branch is part of the
[python-coverage-comment-action](https://github.com/marketplace/actions/python-coverage-comment)
GitHub Action. All the files in this branch are automatically generated and may be
overwritten at any moment.