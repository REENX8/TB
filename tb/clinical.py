"""Clinical safety checks shown to pharmacists.

Turns a patient's comorbidities, drug allergies and age into concrete Thai
cautions about the drugs actually on their schedule. These are decision
*support* messages — they never change a regimen automatically.

Sources: แนวทางการควบคุมวัณโรคประเทศไทย (Thai NTP guideline) and the WHO
consolidated guidelines on drug-susceptible TB treatment.
"""
from __future__ import annotations

from tb.models import Patient
from tb.regimen import calculate_regimen

# Comorbidities a pharmacist can tick on the patient record.
COMORBIDITY_OPTIONS = {
    "hiv": "ติดเชื้อ HIV",
    "diabetes": "เบาหวาน",
    "liver": "โรคตับ / ตับอักเสบ",
    "kidney": "โรคไตเรื้อรัง",
    "gout": "เกาต์ / กรดยูริกสูง",
    "pregnancy": "ตั้งครรภ์",
    "breastfeeding": "ให้นมบุตร",
    "epilepsy": "โรคลมชัก",
    "eye_disease": "โรคทางสายตา",
    "alcohol": "ดื่มสุราเป็นประจำ",
}

# Drug families keyed by the prefix used in DRUG_IMAGES names.
DRUG_CLASSES = {
    "INH": "isoniazid",
    "Rifampicin": "rifampicin",
    "PZA": "pyrazinamide",
    "EMB": "ethambutol",
    "Levofloxacin": "fluoroquinolone",
    "Amikacin": "aminoglycoside",
    "Streptomycin": "aminoglycoside",
}

# Names a patient's allergy record may use for each drug, so "แพ้ไรแฟมปิซิน"
# still matches the "Rifampicin 450mg" on their schedule.
DRUG_ALIASES = {
    "INH": ("inh", "isoniazid", "ไอเอ็นเอช", "ไอโซไนอะซิด", "ไอโซไนอาซิด"),
    "Rifampicin": ("rifampicin", "rifampin", "rifa", "ไรแฟมปิซิน", "ไรแฟม"),
    "PZA": ("pza", "pyrazinamide", "ไพราซินาไมด์", "ไพราซิน"),
    "EMB": ("emb", "ethambutol", "อีแทมบูทอล", "อีแทม"),
    "Levofloxacin": ("levofloxacin", "levo", "ลีโวฟลอกซาซิน", "ลีโว"),
    "Amikacin": ("amikacin", "อะมิคาซิน", "อะมิกาซิน"),
    "Streptomycin": ("streptomycin", "สเตรปโตมัยซิน", "สเตรป"),
}

LEVEL_ORDER = {"danger": 0, "warning": 1, "info": 2}


def normalize_comorbidities(values) -> str | None:
    """Whitelist submitted comorbidity keys into the stored CSV form."""
    keys = [v for v in values if v in COMORBIDITY_OPTIONS]
    return ",".join(dict.fromkeys(keys)) or None


def drug_classes(regimen: dict) -> set[str]:
    """Map a regimen's drug names onto their drug families."""
    classes = set()
    for name in regimen:
        for prefix, cls in DRUG_CLASSES.items():
            if name.startswith(prefix):
                classes.add(cls)
    return classes


def _matching_allergy(allergy: str, drug_name: str) -> bool:
    text = allergy.strip().lower()
    if not text:
        return False
    if text in drug_name.lower():
        return True
    for prefix, aliases in DRUG_ALIASES.items():
        if not drug_name.startswith(prefix):
            continue
        if any(alias in text for alias in aliases):
            return True
    return False


def allergy_conflicts(patient: Patient, regimen: dict) -> list[tuple[str, str]]:
    """Return (allergy text, drug on schedule) pairs that clash."""
    conflicts = []
    for allergy in patient.allergy_list:
        for drug_name in regimen:
            if _matching_allergy(allergy, drug_name):
                conflicts.append((allergy, drug_name))
    return conflicts


def _comorbidity_alerts(keys: set[str], classes: set[str]) -> list[dict]:
    alerts: list[dict] = []

    def add(level: str, title: str, text: str) -> None:
        alerts.append({"level": level, "title": title, "text": text})

    if "hiv" in keys:
        if "isoniazid" in classes:
            add("info", "HIV + INH",
                "ให้ Pyridoxine (วิตามิน B6) 25 มก./วัน ร่วมด้วย "
                "เพื่อป้องกันปลายประสาทอักเสบ")
        if "rifampicin" in classes:
            add("warning", "HIV + Rifampicin",
                "Rifampicin เร่งการทำลายยาต้านไวรัส (PI/NNRTI) "
                "ปรึกษาแพทย์เรื่องการปรับสูตร/ขนาดยาต้านไวรัส")
    if "diabetes" in keys:
        if "isoniazid" in classes:
            add("info", "เบาหวาน + INH",
                "พิจารณาให้วิตามิน B6 ร่วมด้วย เพราะเสี่ยงปลายประสาทอักเสบสูงขึ้น")
        if "rifampicin" in classes:
            add("warning", "เบาหวาน + Rifampicin",
                "Rifampicin ลดระดับยาเบาหวานกลุ่ม sulfonylurea "
                "ติดตามระดับน้ำตาลใกล้ชิด")
    if "liver" in keys and classes & {"isoniazid", "rifampicin", "pyrazinamide"}:
        add("danger", "โรคตับ",
            "ยา INH / Rifampicin / PZA เป็นพิษต่อตับ "
            "ติดตามค่าเอนไซม์ตับ (LFT) และเฝ้าระวังตัวเหลือง ตาเหลือง เบื่ออาหาร")
    if "kidney" in keys:
        if classes & {"ethambutol", "pyrazinamide"}:
            add("warning", "โรคไตเรื้อรัง",
                "EMB และ PZA ขับทางไต ควรปรับเป็น 3 ครั้ง/สัปดาห์ "
                "หรือปรับขนาดตามค่าการทำงานของไต (CrCl)")
        if "aminoglycoside" in classes:
            add("danger", "โรคไต + ยาฉีดกลุ่ม aminoglycoside",
                "Streptomycin / Amikacin เป็นพิษต่อไตและประสาทหู "
                "ควรหลีกเลี่ยงหรือติดตามระดับยาอย่างใกล้ชิด")
    if "gout" in keys and "pyrazinamide" in classes:
        add("warning", "เกาต์ + PZA",
            "PZA เพิ่มกรดยูริกในเลือด อาจกระตุ้นข้ออักเสบ "
            "ให้ดื่มน้ำมาก ๆ และติดตามอาการปวดข้อ")
    if "pregnancy" in keys:
        if "aminoglycoside" in classes:
            add("danger", "ตั้งครรภ์ + ยาฉีด",
                "ห้ามใช้ Streptomycin / Amikacin ในหญิงตั้งครรภ์ "
                "เพราะเป็นพิษต่อประสาทหูของทารก")
        if "fluoroquinolone" in classes:
            add("warning", "ตั้งครรภ์ + Levofloxacin",
                "ควรหลีกเลี่ยงยากลุ่ม fluoroquinolone ปรึกษาแพทย์ก่อนใช้")
        if "isoniazid" in classes:
            add("info", "ตั้งครรภ์ + INH",
                "ให้วิตามิน B6 ร่วมด้วยตลอดการรักษา")
    if "breastfeeding" in keys and "isoniazid" in classes:
        add("info", "ให้นมบุตร + INH",
            "ให้วิตามิน B6 แก่มารดา และพิจารณาให้ทารกที่กินนมแม่ด้วย")
    if "epilepsy" in keys and "isoniazid" in classes:
        add("warning", "โรคลมชัก + INH",
            "INH มีปฏิกิริยากับ phenytoin / carbamazepine "
            "ทำให้ระดับยากันชักสูงขึ้น ควรติดตามระดับยา")
    if "eye_disease" in keys and "ethambutol" in classes:
        add("warning", "โรคทางสายตา + EMB",
            "ตรวจการมองเห็นและการแยกสีเขียว-แดงก่อนเริ่มยาและระหว่างการรักษา")
    if "alcohol" in keys and classes & {"isoniazid", "rifampicin", "pyrazinamide"}:
        add("warning", "ดื่มสุราเป็นประจำ",
            "เพิ่มความเสี่ยงตับอักเสบจากยาและการขาดยา "
            "แนะนำงดสุราตลอดการรักษาและติดตาม LFT")
    return alerts


def get_clinical_alerts(patient: Patient, regimen: dict | None = None) -> list[dict]:
    """Cautions for this patient's current regimen, most severe first."""
    if regimen is None:
        regimen = calculate_regimen(patient.weight)
    if not regimen:
        return []

    classes = drug_classes(regimen)
    alerts: list[dict] = []

    for allergy, drug_name in allergy_conflicts(patient, regimen):
        alerts.append({
            "level": "danger",
            "title": "ประวัติแพ้ยาตรงกับยาในตาราง",
            "text": (
                f"ผู้ป่วยมีประวัติแพ้ “{allergy}” แต่ตารางยายังมี {drug_name} "
                "กรุณาตรวจสอบและปรับสูตรยาก่อนจ่ายยา"
            ),
        })

    alerts.extend(_comorbidity_alerts(set(patient.comorbidity_keys), classes))

    if patient.age >= 60 and classes & {"isoniazid", "rifampicin", "pyrazinamide"}:
        alerts.append({
            "level": "info",
            "title": "ผู้สูงอายุ",
            "text": (
                "อายุ 60 ปีขึ้นไปเสี่ยงตับอักเสบจากยาสูงขึ้น "
                "ควรติดตามค่าเอนไซม์ตับและอาการไม่พึงประสงค์ถี่ขึ้น"
            ),
        })
    if patient.age <= 5 and "ethambutol" in classes:
        alerts.append({
            "level": "warning",
            "title": "เด็กเล็ก + EMB",
            "text": (
                "เด็กอายุน้อยประเมินการมองเห็นได้ยาก "
                "ควรใช้ EMB เท่าที่จำเป็นและติดตามอาการทางตาอย่างใกล้ชิด"
            ),
        })

    alerts.sort(key=lambda a: LEVEL_ORDER.get(a["level"], 9))
    return alerts
