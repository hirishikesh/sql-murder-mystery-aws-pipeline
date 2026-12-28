WITH killer AS (
 SELECT DISTINCT p.person_name
 FROM {person} p
 JOIN {drivers_license} d ON d.license_id=p.license_id
 JOIN {get_fit_now_member} m ON m.person_id=p.person_id
 JOIN {get_fit_now_check_in} c ON c.membership_id=m.member_id
 WHERE m.member_id LIKE '48Z%' AND m.membership_status='gold'
   AND d.plate_number LIKE '%H42W%' AND c.check_in_date=20180109
), organizer AS (
 SELECT p.person_name
 FROM {person} p
 JOIN {drivers_license} d ON d.license_id=p.license_id
 JOIN {facebook_event_checkin} f ON f.person_id=p.person_id
 WHERE d.gender='female' AND d.height BETWEEN 65 AND 67
   AND d.hair_color='red' AND d.car_make='Tesla' AND d.car_model='Model S'
   AND f.event_name='SQL Symphony Concert' AND f.event_date BETWEEN 20171201 AND 20171231
 GROUP BY p.person_id,p.person_name HAVING COUNT(*)=3
)
SELECT k.person_name AS killer_name, o.person_name AS organizer_name
FROM killer k CROSS JOIN organizer o
