from acquire import urls,fetch
from concurrent.futures import ThreadPoolExecutor
supplementary=[
("vendor","adi-power-studio","adi-power-studio-v1-5-4-0-setup.exe","https://www.analog.com/media/en/evaluation-boards-kits/evaluation-software/adi-power-studio-v1-5-4-0-setup.exe","Power Studio Systemizer Windows installer"),
("extra","KiPIDA","KiPIDA.zip","https://codeload.github.com/kbralten/KiPIDA/zip/HEAD","different DC PI project; alternative for unavailable krosa project"),
("extra","KiPI","KiPI.zip","https://codeload.github.com/drewsum/KiPI/zip/HEAD","different DC PI project; alternative for unavailable krosa project"),
("vendor","ti-tina","sloc242c.zip","https://dr-download.ti.com/design-tools-simulation/simulation-tool/MD-1D8ewk4hzV/01.00.00.0C/sloc242c.zip","publicly downloadable Japanese TINA-TI installer"),
("vendor","ti-tina","sboc461.zip","https://dr-download.ti.com/software-development/support-software/MD-GEnyA0k1ul/01.00.00.00/sboc461.zip","public ADS127L01 TINA-TI reference model"),
("vendor","keysight-ads","SIPro_and_PIPro.pdf","https://edadownload.software.keysight.com/eedl/ads/2016_01/pdf/SIPro_and_PIPro.pdf","Keysight user documentation (ADS 2016.01)"),
("vendor","cadence-sigrity","sigrity-powersi-extraction-best-practices-an.pdf","https://www.cadence.com/content/dam/cadence-www/global/en_US/documents/tools/ic-package-design-analysis/sigrity-resources/sigrity-powersi-extraction-best-practices-an.pdf","Cadence PowerSI extraction application note"),
("vendor","adi-power-studio","adi-power-studio.pdf","https://investor.analog.com/node/29816/pdf","ADI product introduction"),
]
if __name__=='__main__':
 with ThreadPoolExecutor(8) as pool:list(pool.map(fetch,supplementary))

