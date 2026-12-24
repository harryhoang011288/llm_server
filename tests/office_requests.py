"""Everyday requests about attached files, as people type them, and the Office operations that may answer them.

"" means normal chat may answer. tests/test_office_menu.py checks the parts that need no model;
tools/benchmark_requests.py runs them from start to finish with a real one."""

TOTAL = {"data_aggregate", "data_analyze", ""}
LOOK = {"data_filter", "data_analyze", "excel_read", ""}
EDIT = {"excel_batch"}
ORDER = {"excel_batch", "data_filter", "data_aggregate"}
CHAT = {""}

ENGLISH = [
    ("Add up the revenue column for me", "xlsx", TOTAL),
    ("what's my best selling product?", "xlsx", TOTAL),
    ("Get rid of the empty rows", "xlsx", EDIT),
    ("Highlight anything over 1000 in red", "xlsx", EDIT),
    ("Can you put the sheet in order of date, newest first", "xlsx", ORDER),
    ("Rename the second tab to Budget 2027", "xlsx", EDIT),
    ("Freeze the top row", "xlsx", EDIT),
    ("make column C show as euros", "xlsx", EDIT),
    ("Add a column with the profit, revenue minus cost", "xlsx", EDIT),
    ("Which invoices are still unpaid?", "xlsx", LOOK),
    ("Turn this into a bar chart", "xlsx", {"chart_create"}),
    ("Take out the duplicates and give me a clean copy", "xlsx", {"excel_batch", "data_filter"}),
    ("change every Hanoi to Ha Noi", "xlsx", EDIT),
    ("hide column D", "xlsx", EDIT),
    ("Is there anything odd in these numbers?", "xlsx", {"data_profile", "data_analyze", ""}),
    ("Shorten this and keep the main points", "docx", {"word_read", ""}),
    ("Swap the word client for customer everywhere", "docx", {"word_find_replace"}),
    ("Save this as a PDF", "docx", {"file_convert"}),
    ("What changed between these two versions?", "docx docx", {"word_compare"}),
    ("Put it into Vietnamese", "docx", {"document_translate", ""}),
    ("Leave a comment on paragraph 3 saying please check the date", "docx", {"word_add_comments"}),
    ("Does this contract have anything about late payment?", "docx", {"contract_review", "office_search_content", ""}),
    ("Stick these PDFs together", "pdf pdf", {"pdf_merge"}),
    ("Pull pages 2 to 5 out into a new file", "pdf", {"pdf_split"}),
    ("Black out the phone number 0901234567", "pdf", {"pdf_redact"}),
    ("It's a scan, can you read page 1?", "pdf", {"pdf_ocr"}),
    ("Get the table on page 3 into Excel", "pdf", {"pdf_extract_tables"}),
    ("What does page 4 say?", "pdf", {"pdf_read", ""}),
    ("Change the title of slide 2 to Results", "pptx", {"ppt_edit_slide"}),
    ("add notes to slide 3: thank the team", "pptx", {"ppt_speaker_notes"}),
    ("Summarise the deck in five bullets", "pptx", {"ppt_read", ""}),
    ("Make me a 6 slide deck about remote work", "", {"ppt_create", ""}),
    ("Write a one page Word report on our Q3 results", "", {"word_create", ""}),
    ("Zip these up for me", "docx pdf", {"office_package_files"}),
    ("How do I freeze the top row in Excel?", "xlsx", CHAT),
    ("What is the difference between docx and pdf?", "docx", CHAT),
    ("thanks, that looks great", "xlsx", CHAT),
    ("Don't change the file, just tell me what the total would be", "xlsx", TOTAL),
    ("write a poem about spreadsheets", "xlsx", CHAT),
    ("Can you explain the formula in C5?", "xlsx", {"excel_read", "data_analyze", ""}),
]
VIETNAMESE = [
    ("Cộng cột doanh thu giúp mình", "xlsx", TOTAL),
    ("Sản phẩm nào bán chạy nhất?", "xlsx", TOTAL),
    ("Bỏ hết mấy dòng trống đi", "xlsx", EDIT),
    ("Tô đỏ những ô lớn hơn 1000", "xlsx", EDIT),
    ("Sắp xếp lại theo ngày, mới nhất lên đầu", "xlsx", ORDER),
    ("Đổi tên sheet thứ hai thành Ngân sách 2027", "xlsx", EDIT),
    ("Cố định dòng đầu tiên", "xlsx", EDIT),
    ("Cho cột C hiển thị kiểu tiền Việt", "xlsx", EDIT),
    ("Thêm cột lợi nhuận bằng doanh thu trừ chi phí", "xlsx", EDIT),
    ("Hóa đơn nào chưa thanh toán?", "xlsx", LOOK),
    ("Vẽ biểu đồ cột từ bảng này", "xlsx", {"chart_create"}),
    ("Xoá mấy dòng bị trùng rồi gửi mình file sạch", "xlsx", {"excel_batch", "data_filter"}),
    ("đổi hết Hanoi thành Hà Nội", "xlsx", EDIT),
    ("ẩn cột D giúp mình", "xlsx", EDIT),
    ("Tóm tắt file này giúp mình", "docx", {"word_read", ""}),
    ("Thay chữ khách hàng thành đối tác trong cả bài", "docx", {"word_find_replace"}),
    ("Chuyển sang PDF giúp em", "docx", {"file_convert"}),
    ("Hai bản này khác nhau chỗ nào?", "docx docx", {"word_compare"}),
    ("Dịch sang tiếng Anh", "docx", {"document_translate", ""}),
    ("Ghép mấy file PDF này lại", "pdf pdf", {"pdf_merge"}),
    ("Tách trang 2 đến 5 ra file riêng", "pdf", {"pdf_split"}),
    ("Che số điện thoại 0901234567 đi", "pdf", {"pdf_redact"}),
    ("Bản scan này đọc giúp mình trang 1", "pdf", {"pdf_ocr"}),
    ("Lấy bảng ở trang 3 ra Excel", "pdf", {"pdf_extract_tables"}),
    ("Sửa tiêu đề slide 2 thành Kết quả", "pptx", {"ppt_edit_slide"}),
    ("Làm slide 6 trang về làm việc từ xa", "", {"ppt_create", ""}),
    ("Nén mấy file này lại", "docx pdf", {"office_package_files"}),
    ("Làm sao để cố định dòng đầu trong Excel?", "xlsx", CHAT),
    ("cảm ơn, đẹp rồi", "xlsx", CHAT),
    ("Đừng sửa file, chỉ nói tổng là bao nhiêu thôi", "xlsx", TOTAL),
]
# Vietnamese typed without accents, as on many phones and keyboards.
PLAIN = [
    ("tinh tong cot doanh thu", "xlsx", TOTAL),
    ("xoa cac dong trung", "xlsx", {"excel_batch", "data_filter"}),
    ("sap xep theo ngay giam dan", "xlsx", ORDER),
    ("doi ten sheet 2 thanh Ngan sach", "xlsx", EDIT),
    ("ve bieu do cot", "xlsx", {"chart_create"}),
    ("chuyen sang pdf", "docx", {"file_convert"}),
    ("ghep cac file pdf nay lai", "pdf pdf", {"pdf_merge"}),
    ("tach trang 2 den 5", "pdf", {"pdf_split"}),
    ("dich sang tieng anh", "docx", {"document_translate", ""}),
    ("so sanh hai ban nay", "docx docx", {"word_compare"}),
]
REQUESTS = {"English": ENGLISH, "Vietnamese": VIETNAMESE, "Vietnamese without accents": PLAIN}
