"""Pages that answer common questions. An index of the wider web reads them first. Made by tools/make_head_start.py."""
from itertools import chain, zip_longest

EDITION = "2026-12-28"      # another one is read again by every index


def pages(languages) -> list:
    """Their addresses, the most useful first."""
    lists = [text.split() for language, text in _PAGES.items() if not languages or language in languages]
    return [url for url in chain(*zip_longest(*lists)) if url]


_PAGES = {
    "vi": """
https://tamanhhospital.vn/cach-ha-sot-cho-tre/
https://www.vinmec.com/vie/bai-viet/cao-huyet-ap-trieu-chung-nguyen-nhan-va-cach-dieu-tri-vi
https://tamanhhospital.vn/benh/sot-xuat-huyet/
https://www.vinmec.com/vie/bai-viet/dau-da-day-an-gi-de-nhanh-khoi-benh-vi
https://tamanhhospital.vn/cach-tri-mat-ngu/
https://www.vinmec.com/vie/bai-viet/bi-cam-cum-nen-uong-thuoc-gi-vi
https://www.vinmec.com/vie/bai-viet/chi-so-duong-huyet-cua-nguoi-binh-thuong-la-bao-nhieu-vi
https://www.vinmec.com/vie/bai-viet/cach-do-va-tinh-chi-so-bmi-theo-huong-dan-cua-vien-dinh-duong-quoc-gia-vi
https://www.vinmec.com/vie/bai-viet/lich-tiem-phong-day-du-cho-tre-tu-0-24-thang-tuoi-vi
https://nutrihome.vn/ba-bau-khong-nen-an-gi/
https://tamanhhospital.vn/dau-hieu-mang-thai/
https://www.vinmec.com/vie/bai-viet/gan-nhiem-mo-co-may-cap-do-muc-do-nguy-hiem-ra-sao-vi
https://www.vinmec.com/vie/bai-viet/6-cach-don-gian-de-giam-mo-bung-dua-tren-khoa-hoc-vi
https://tamanhhospital.vn/benh/dau-lung-duoi/
https://tamanhhospital.vn/mau-nhiem-mo-nen-an-gi-kieng-gi/
https://www.mediplus.vn/suc-khoe/mot-ngay-uong-bao-nhieu-nuoc-la-du.html
https://www.vinmec.com/vie/bai-viet/cach-dieu-tri-benh-tieu-chay-o-tre-em-vi
https://www.vinmec.com/vie/bai-viet/dau-hieu-cho-biet-co-thieu-vitamin-d-vi
https://tamanhhospital.vn/sot-viem-hong-bao-lau-thi-khoi/
https://tamanhhospital.vn/benh-gout-kieng-gi-an-gi/
https://tamanhhospital.vn/xet-nghiem-mau-co-can-nhin-an-khong/
https://www.vinmec.com/vie/bai-viet/dot-quy-nguyen-nhan-dau-hieu-nhan-biet-cach-phong-tranh-vi
https://www.vinmec.com/vie/bai-viet/cac-cach-ha-sot-nhanh-cho-tre-cha-me-can-biet-vi
https://tamanhhospital.vn/huyet-ap-cao-nhat-la-bao-nhieu/
https://www.vinmec.com/vie/bai-viet/sot-xuat-huyet-o-nguoi-lon-trieu-chung-va-cach-dieu-tri-vi
https://www.vinmec.com/vie/bai-viet/benh-dau-da-day-khong-nen-an-gi-vi
https://nhathuoclongchau.com.vn/bai-viet/15-cach-tri-mat-ngu-hieu-qua-tai-nha-khong-can-dung-thuoc.html
https://hellobacsi.com/ho-va-benh-duong-ho-hap/benh-cum/cam-cum-uong-thuoc-gi-2/
https://tamanhhospital.vn/bang-chi-so-duong-huyet-chuan/
https://www.vinmec.com/vie/bai-viet/chi-so-bmi-bao-nhieu-la-binh-thuong-vi
https://vnvc.vn/lich-tiem-chung-cho-tre-0-24-thang/
https://www.vinmec.com/vie/bai-viet/11-thuc-pham-va-do-uong-can-tranh-su-dung-khi-mang-thai-vi
https://www.vinmec.com/vie/bai-viet/cac-dau-hieu-co-thai-ban-co-tu-nhan-biet-vi
https://www.vinmec.com/vie/benh/gan-nhiem-mo-3147
https://tamanhhospital.vn/cach-giam-mo-bung-tren/
https://www.vinmec.com/vie/bai-viet/dau-lung-duoi-nguyen-nhan-dieu-tri-vi
https://tamanhhospital.vn/mo-mau-cao-nen-an-gi/
https://www.vinmec.com/vie/bai-viet/uong-nuoc-bao-nhieu-la-du-vi
https://www.vinmec.com/vie/bai-viet/tieu-chay-o-tre-em-tai-sao-xay-ra-va-lam-nao-de-ngan-chan-vi
https://diag.vn/blog/nutrition/thieu-vitamin-d-nguyen-nhan-dau-hieu-va-cach-bo-sung/
https://nhathuoclongchau.com.vn/bai-viet/sot-viem-hong-bao-lau-thi-khoi-dau-hieu-hoi-phuc-va-cach-cham-soc.html
https://www.vinmec.com/vie/bai-viet/nguoi-bi-benh-gut-kieng-an-gi-vi
https://www.vinmec.com/vie/bai-viet/xet-nghiem-nhom-mau-co-can-nhin-khong-vi
https://www.vinmec.com/vie/bai-viet/7-dau-hieu-dot-quy-ban-can-biet-vi
https://hellobacsi.com/nuoi-day-con/nhi-khoa/van-de-nhi-khoa-khac/cach-ha-sot-cho-tre/
https://benhvienthucuc.vn/hoi-dap-chuyen-gia/tim-mach/huyet-ap-cao-la-bao-nhieu
https://www.vinmec.com/vie/bai-viet/cac-bien-chung-thuong-gap-cua-sot-xuat-huyet-vi
https://nhathuoclongchau.com.vn/bai-viet/goi-y-55-mon-an-tot-nhat-cho-nguoi-dau-da-day.html
https://www.vinmec.com/vie/bai-viet/8-bien-phap-khac-phuc-tai-nha-cho-chung-mat-ngu-vi
https://www.vinmec.com/vie/bai-viet/luu-y-trong-dieu-tri-cam-cum-vi
https://benhvienthucuc.vn/hoi-dap-chuyen-gia/tim-mach/chi-so-duong-huyet-binh-thuong-la-bao-nhieu
https://hongngochospital.vn/vi/chi-so-bmi-bao-nhieu-la-beo-phi
https://tiemchunglongchau.com.vn/kien-thuc-tiem-chung/lich-tiem-chung-cho-tre-tu-0-den-6-tuoi-day-du-chi-tiet
https://tamanhhospital.vn/co-bau-khong-nen-an-gi/
https://www.vinmec.com/vie/bai-viet/11-dau-hieu-mang-thai-som-nhat-cua-thai-ky-vi
https://hellobacsi.com/benh-tieu-hoa/benh-gan/gan-nhiem-mo-co-nguy-hiem-khong-2/
https://tamanhhospital.vn/cach-giam-mo-bung/
https://www.vinmec.com/vie/bai-viet/nguyen-nhan-bi-dau-lung-duoi-o-nu-vi
https://www.vinmec.com/vie/bai-viet/che-do-giam-mo-mau-cho-nguoi-co-mo-mau-cao-vi
https://www.vinmec.com/vie/bai-viet/ban-nen-uong-bao-nhieu-nuoc-moi-ngay-vi
https://tamanhhospital.vn/tieu-chay-o-tre-em/
https://www.vinmec.com/vie/bai-viet/dau-hieu-cho-thay-tre-bi-thieu-vitamin-d-vi
https://tiemchunglongchau.com.vn/kien-thuc-tiem-chung/sot-viem-hong-bao-lau-khoi-dau-hieu-hoi-phuc-va-cach-cham-soc
https://www.vinmec.com/vie/bai-viet/che-do-an-cho-nguoi-benh-gout-vi
https://nhathuoclongchau.com.vn/bai-viet/giai-dap-truoc-khi-xet-nghiem-mau-co-duoc-an-khong.html
https://tamanhhospital.vn/dau-hieu-dot-quy-truoc-1-tuan/
https://www.vinmec.com/vie/bai-viet/huong-dan-ha-sot-thong-thuong-cho-tre-vi
https://www.vinmec.com/vie/bai-viet/huyet-ap-bao-nhieu-la-binh-thuong-vi
https://hellobacsi.com/benh-truyen-nhiem/sot-xuat-huyet/sot-xuat-huyet/
https://hongngochospital.vn/vi/nguoi-benh-dau-da-day-kieng-an-gi
https://www.vinmec.com/vie/bai-viet/cach-giam-mat-ngu-khong-dung-thuoc-vi
https://nhathuoclongchau.com.vn/bai-viet/cac-nhom-thuoc-tri-cam-cum-va-luu-y-khi-su-dung.html
https://benhvien199.vn/tin-tuc/chi-so-duong-huyet-binh-thuong-la-bao-nhieu-cach-doc-va-kiem-soat-dung-chuan_dt
https://tamanhhospital.vn/cong-cu/tinh-bmi-online/
https://vnvc.vn/lich-tiem-chung-day-du-nhat-cho-tre-theo-tung-thang-tuoi/
https://hongngochospital.vn/vi/tong-hop-cac-loai-thuc-pham-ba-bau-nen-an-va-khong-nen-an
https://www.huggies.com.vn/thu-thai/dau-hieu-nhan-biet-co-thai/10-dau-hieu-mang-thai-de-nhan-biet-nhat
https://medlatec.vn/tin-tuc/gan-nhiem-mo-co-nguy-hiem-khong-va-phuong-phap-dieu-tri
https://hellobacsi.com/the-duc-the-thao/dong-luc-tap-luyen/giam-mo-bung-de-dang/
https://vnexpress.net/dau-lung-duoi-la-dau-hieu-benh-gi-5058515.html
https://benhvienanphu.vn/bai-viet/mo-mau-cao-nen-an-gi-va-kieng-gi
https://nhathuoclongchau.com.vn/bai-viet/mot-ngay-uong-bao-nhieu-nuoc-la-du-thoi-diem-uong-nuoc-tot-nhat-trong-ngay-la-khi-nao.html
https://hellobacsi.com/nuoi-day-con/nhi-khoa/benh-truyen-nhiem-tre-em/tieu-chay-o-tre-em/
https://vnexpress.net/8-dau-hieu-co-the-thieu-vitamin-d-4611079.html
https://www.vinmec.com/vie/bai-viet/viem-hong-khi-nao-nguy-hiem-can-di-kham-vi
https://hellobacsi.com/benh-co-xuong-khop/viem-khop/benh-gout-nen-an-gi-va-kieng-gi/
https://www.vinmec.com/vie/bai-viet/an-roi-co-xet-nghiem-mau-chinh-xac-nua-hay-khong-vi
https://tamanhhospital.vn/dau-hieu-dot-quy/
https://nhathuoclongchau.com.vn/bai-viet/bat-mi-5-cach-ha-sot-nhanh-cho-tre-an-toan-va-hieu-qua.html
https://diag.vn/blog/blood-pressure/huyet-ap-cao/
https://nhathuoclongchau.com.vn/bai-viet/trieu-chung-benh-sot-xuat-huyet-o-nguoi-lon-tu-nhe-den-nang.html
https://hellobacsi.com/benh-tieu-hoa/van-de-tieu-hoa-khac/nguoi-bi-dau-da-day-nen-an-gi/
https://ecopharma.com.vn/meo-chua-mat-ngu-dan-gian/
https://medlatec.vn/tin-tuc/bi-cam-cum-uong-thuoc-gi-cac-loai-thuoc-cum-pho-bien-hien-nay-s64-n33484
https://tamanhhospital.vn/co-the-nguoi/duong-huyet/
https://smart-calculators.net/vi-VN/tools/bmi
https://tiemchunglongchau.com.vn/kien-thuc-tiem-chung/lich-tiem-chung-cho-be-tu-0-12-thang-tuoi-checklist-day-du-2026
https://hongngochospital.vn/vi/thuc-pham-me-bau-can-kieng
https://hellobacsi.com/mang-thai/thai-ky/tam-ca-nguyet-1/dau-hieu-mang-thai-tuan-dau/
https://tamanhhospital.vn/benh/gan-nhiem-mo/
https://nhathuoclongchau.com.vn/bai-viet/12-thoi-quen-giam-mo-bung-hieu-qua-trong-30-ngay.html
https://tamanhhospital.vn/dau-lung-duoi-gan-mong/
https://vnexpress.net/an-va-kieng-gi-khi-mo-mau-cao-5125142.html
https://hellobacsi.com/suc-khoe/kien-thuc-suc-khoe/moi-ngay-nen-uong-bao-nhieu-nuoc/
https://hellobacsi.com/nuoi-day-con/tre-1-5-tuoi/tieu-hoa-khoe-tang-can-deu/ban-nen-lam-gi-khi-tre-mac-benh-tieu-chay/
https://hellobacsi.com/nuoi-day-con/nhi-khoa/suy-dinh-duong-tre-em/8-dau-hieu-thieu-vitamin-d-o-tre/
https://tamanhhospital.vn/cach-tri-viem-hong/
https://tamanhhospital.vn/benh-gut-kieng-an-rau-gi/
https://bachmai.gov.vn/bai-viet/nhung-xet-nghiem-nao-khong-can-nhin-an?id=13d10fb3-b71b-af73-6245-67faf4ade31a
https://nutrihome.vn/dau-hieu-dot-quy/
""",
    "en": """
""",
}
