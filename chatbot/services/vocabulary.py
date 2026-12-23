"""
Vocabulary used by the rule-based language understanding.
Extend freely: keys are canonical names, values are lowercase aliases (English, Hinglish, Hindi).
"""

# Canonical brand -> lowercase aliases (English, Hinglish, Hindi).
BRANDS = {'Maruti Suzuki': ['maruti suzuki', 'maruti', 'suzuki', 'मारुति', 'मारुती'],
 'Hyundai': ['hyundai', 'hundai', 'huyndai', 'हुंडई', 'ह्युंडई'],
 'Tata': ['tata', 'टाटा'],
 'Mahindra': ['mahindra', 'mahindra & mahindra', 'महिंद्रा'],
 'Honda': ['honda', 'होंडा'],
 'Toyota': ['toyota', 'टोयोटा'],
 'Kia': ['kia', 'किआ'],
 'MG': ['mg', 'mg motor', 'morris garages', 'एमजी'],
 'Skoda': ['skoda', 'स्कोडा'],
 'Volkswagen': ['volkswagen', 'vw', 'फॉक्सवैगन'],
 'Renault': ['renault', 'रेनॉल्ट'],
 'Nissan': ['nissan', 'निसान'],
 'Ford': ['ford', 'फोर्ड'],
 'Jeep': ['jeep', 'जीप'],
 'Citroen': ['citroen', 'citroën'],
 'BMW': ['bmw', 'बीएमडब्ल्यू', 'बीएमडब्लू'],
 'Mercedes-Benz': ['mercedes-benz', 'mercedes benz', 'mercedes', 'merc', 'benz', 'मर्सिडीज'],
 'Audi': ['audi', 'ऑडी'],
 'Volvo': ['volvo', 'वोल्वो'],
 'Jaguar': ['jaguar', 'जगुआर'],
 'Land Rover': ['land rover', 'range rover', 'landrover', 'लैंड रोवर', 'रेंज रोवर'],
 'Lexus': ['lexus'],
 'Porsche': ['porsche', 'पोर्शे'],
 'Mini': ['mini cooper', 'mini'],
 'BYD': ['byd'],
 'Fiat': ['fiat'],
 'Chevrolet': ['chevrolet', 'chevy'],
 'Isuzu': ['isuzu'],
 'Force Motors': ['force motors', 'force gurkha']}

# Popular models -> brand. Used to recognise "X5" or "Creta" without the brand name.
MODELS = {'BMW': ['x1', 'x3', 'x5', 'x7', '3 series', '5 series', '7 series', '2 series', 'gran coupe', 'z4', 'ix',
         'i4', 'i7', 'm340i'],
 'Mercedes-Benz': ['c-class', 'c class', 'e-class', 'e class', 's-class', 's class', 'gla', 'glc', 'gle',
                   'gls', 'a-class', 'a class', 'eqs', 'g-class', 'g wagon'],
 'Audi': ['a4', 'a6', 'a8', 'q3', 'q5', 'q7', 'q8', 'e-tron'],
 'Maruti Suzuki': ['swift', 'dzire', 'baleno', 'brezza', 'vitara brezza', 'ertiga', 'wagon r', 'wagonr',
                   'alto', 'celerio', 'ciaz', 'ignis', 's-presso', 'xl6', 'grand vitara', 'fronx', 'jimny',
                   'invicto', 'eeco', 'ritz'],
 'Hyundai': ['creta', 'venue', 'i20', 'i10', 'grand i10', 'verna', 'aura', 'alcazar', 'tucson', 'exter',
             'santro', 'ioniq 5', 'elantra'],
 'Tata': ['nexon', 'punch', 'harrier', 'safari', 'altroz', 'tiago', 'tigor', 'curvv', 'hexa'],
 'Mahindra': ['xuv700', 'xuv 700', 'xuv300', 'xuv 300', 'xuv 3xo', 'xuv3xo', 'scorpio', 'scorpio n',
              'scorpio-n', 'thar', 'bolero', 'marazzo', 'kuv100', 'xuv500', 'be 6', 'xev 9e'],
 'Honda': ['city', 'amaze', 'elevate', 'jazz', 'wr-v', 'civic', 'accord'],
 'Toyota': ['fortuner', 'innova', 'innova crysta', 'innova hycross', 'hycross', 'glanza', 'urban cruiser',
            'hyryder', 'camry', 'corolla', 'etios', 'hilux', 'land cruiser', 'rumion'],
 'Kia': ['seltos', 'sonet', 'carens', 'carnival', 'ev6', 'syros'],
 'MG': ['hector', 'astor', 'gloster', 'zs ev', 'comet', 'windsor'],
 'Skoda': ['kushaq', 'slavia', 'octavia', 'superb', 'kodiaq', 'rapid', 'kylaq'],
 'Volkswagen': ['taigun', 'virtus', 'polo', 'vento', 'tiguan'],
 'Renault': ['kwid', 'kiger', 'triber', 'duster'],
 'Nissan': ['magnite', 'kicks'],
 'Ford': ['ecosport', 'endeavour', 'figo', 'aspire', 'freestyle'],
 'Jeep': ['compass', 'meridian', 'wrangler', 'grand cherokee'],
 'Volvo': ['xc40', 'xc60', 'xc90', 's60', 's90'],
 'Land Rover': ['defender', 'discovery', 'evoque', 'velar', 'range rover sport'],
 'Porsche': ['cayenne', 'macan', '911', 'panamera', 'taycan'],
 'Jaguar': ['xf', 'xe', 'f-pace', 'f pace']}

# Hindi (Devanagari) spellings of popular models -> [brand, model].
MODEL_HI = {'क्रेटा': ['Hyundai', 'Creta'],
 'वेन्यू': ['Hyundai', 'Venue'],
 'वरना': ['Hyundai', 'Verna'],
 'आई20': ['Hyundai', 'I20'],
 'स्विफ्ट': ['Maruti Suzuki', 'Swift'],
 'डिजायर': ['Maruti Suzuki', 'Dzire'],
 'बलेनो': ['Maruti Suzuki', 'Baleno'],
 'ब्रेज़ा': ['Maruti Suzuki', 'Brezza'],
 'ब्रेजा': ['Maruti Suzuki', 'Brezza'],
 'अर्टिगा': ['Maruti Suzuki', 'Ertiga'],
 'वैगनआर': ['Maruti Suzuki', 'Wagon R'],
 'ऑल्टो': ['Maruti Suzuki', 'Alto'],
 'नेक्सॉन': ['Tata', 'Nexon'],
 'नेक्सन': ['Tata', 'Nexon'],
 'पंच': ['Tata', 'Punch'],
 'हैरियर': ['Tata', 'Harrier'],
 'सफारी': ['Tata', 'Safari'],
 'थार': ['Mahindra', 'Thar'],
 'स्कॉर्पियो': ['Mahindra', 'Scorpio'],
 'स्कॉर्पियो एन': ['Mahindra', 'Scorpio N'],
 'बोलेरो': ['Mahindra', 'Bolero'],
 'फॉर्च्यूनर': ['Toyota', 'Fortuner'],
 'फॉर्चूनर': ['Toyota', 'Fortuner'],
 'इनोवा': ['Toyota', 'Innova'],
 'इनोवा क्रिस्टा': ['Toyota', 'Innova Crysta'],
 'सेल्टोस': ['Kia', 'Seltos'],
 'सोनेट': ['Kia', 'Sonet'],
 'होंडा सिटी': ['Honda', 'City'],
 'अमेज़': ['Honda', 'Amaze']}

CITIES = ['ahmedabad', 'surat', 'vadodara', 'baroda', 'rajkot', 'gandhinagar', 'bhavnagar', 'jamnagar', 'anand',
 'mumbai', 'pune', 'nagpur', 'nashik', 'thane', 'navi mumbai', 'delhi', 'new delhi', 'gurgaon', 'gurugram',
 'noida', 'ghaziabad', 'faridabad', 'bangalore', 'bengaluru', 'chennai', 'hyderabad', 'kolkata', 'jaipur',
 'udaipur', 'jodhpur', 'lucknow', 'kanpur', 'indore', 'bhopal', 'chandigarh', 'ludhiana', 'amritsar',
 'mohali', 'kochi', 'cochin', 'coimbatore', 'trivandrum', 'thiruvananthapuram', 'visakhapatnam', 'vizag',
 'vijayawada', 'patna', 'ranchi', 'bhubaneswar', 'raipur', 'dehradun', 'goa', 'panaji', 'mysore', 'mysuru',
 'mangalore', 'madurai']

CITY_HI = {'अहमदाबाद': 'Ahmedabad',
 'सूरत': 'Surat',
 'वडोदरा': 'Vadodara',
 'राजकोट': 'Rajkot',
 'मुंबई': 'Mumbai',
 'पुणे': 'Pune',
 'दिल्ली': 'Delhi',
 'नई दिल्ली': 'New Delhi',
 'गुड़गांव': 'Gurugram',
 'नोएडा': 'Noida',
 'बेंगलुरु': 'Bengaluru',
 'चेन्नई': 'Chennai',
 'हैदराबाद': 'Hyderabad',
 'कोलकाता': 'Kolkata',
 'जयपुर': 'Jaipur',
 'लखनऊ': 'Lucknow',
 'इंदौर': 'Indore',
 'भोपाल': 'Bhopal',
 'चंडीगढ़': 'Chandigarh',
 'पटना': 'Patna',
 'गांधीनगर': 'Gandhinagar'}

FUEL_TYPES = {'Petrol': ['petrol', 'gasoline', 'पेट्रोल'],
 'Diesel': ['diesel', 'डीजल', 'डीज़ल'],
 'CNG': ['cng', 'सीएनजी'],
 'Electric': ['electric', 'ev', 'बिजली', 'इलेक्ट्रिक'],
 'Hybrid': ['hybrid', 'हाइब्रिड'],
 'LPG': ['lpg']}

TRANSMISSIONS = {'Automatic': ['automatic', 'auto', 'at', 'amt', 'cvt', 'dct', 'ऑटोमैटिक'],
 'Manual': ['manual', 'mt', 'मैनुअल']}

# Intent keywords. Order matters only for ties.
INTENTS = {'sell': ['sell', 'selling', 'sale my', 'bechna', 'bechni', 'bechni hai', 'bechna hai', 'bech', 'बेचना',
          'बेचनी', 'बेच', 'valuation', 'value of my car', 'price for my car'],
 'buy': ['buy', 'buy a car', 'buying', 'purchase', 'kharid', 'kharidna', 'khareedna', 'leni hai', 'lena hai',
         'chahiye car', 'car chahiye', 'gaadi chahiye', 'gadi chahiye', 'खरीद', 'ख़रीद', 'लेनी है', 'लेना है',
         'looking for a car', 'want a car', 'need a car'],
 'finance': ['finance', 'loan', 'emi', 'financing', 'फाइनेंस', 'फ़ाइनेंस', 'लोन', 'ईएमआई', 'karz', 'udhaar'],
 'inspection': ['inspection', 'inspect', 'carsure', 'car sure', 'checkup', 'check up', 'condition check',
                'जांच', 'जाँच', 'इंस्पेक्शन', 'checkpoint'],
 'dealer': ['dealer registration', 'register as dealer', 'become a dealer', 'dealer', 'dealership', 'डीलर',
            'partner with'],
 'team': ['talk to', 'speak to', 'human', 'agent', 'executive', 'customer care', 'call me', 'callback',
          'call back', 'contact number', 'phone number of', 'baat karni', 'baat karna', 'बात करनी',
          'बात करना', 'संपर्क']}

CARTYPE_WORDS = {'new': ['new car', 'new cars', 'brand new', 'nayi', 'nai gaadi', 'naya', 'नई', 'नया', 'new'],
 'preowned': ['pre-owned', 'preowned', 'pre owned', 'used', 'second hand', 'second-hand', 'secondhand',
              'old car', 'purani', 'purana', 'पुरानी', 'पुराना', 'सेकंड हैंड', 'यूज़्ड'],
 'demo': ['demo', 'डेमो']}

YES_WORDS = ['yes', 'y', 'yeah', 'yep', 'yup', 'sure', 'ok', 'okay', 'haan', 'han', 'ha', 'haa', 'ji', 'ji haan',
 'bilkul', 'zaroor', 'please', 'i agree', 'agree', 'हाँ', 'हां', 'जी', 'जी हाँ', 'ठीक है', 'बिल्कुल',
 'ज़रूर']

NO_WORDS = ['no', 'n', 'nope', 'nah', 'nahi', 'nahin', 'na', 'not now', 'later', 'mat', 'नहीं', 'ना', 'नही', 'no thanks',
 'dont', "don't"]

RESTART_WORDS = ['menu', 'main menu', 'start over', 'restart', 'start again', 'reset', 'home', 'मेनू', 'शुरू से']

HINGLISH_MARKERS = ['hai', 'hain', 'chahiye', 'kya', 'mujhe', 'mera', 'meri', 'karna', 'karni', 'gaadi', 'gadi', 'kitna',
 'kitni', 'kaise', 'kahan', 'nahi', 'haan', 'bechna', 'kharidna', 'lena', 'leni', 'aap', 'hum', 'mein',
 'ke liye', 'wala', 'wali', 'bata', 'batao', 'chalegi', 'dena', 'tak', 'lakh tak', 'bhai', 'sahi']

# Generic 'want/need' words: only mean BUY when no other intent is present.
WEAK_BUY = ['chahiye', 'chaiye', 'lena', 'leni', 'चाहिए', 'want', 'need', 'looking for', 'interested in']
