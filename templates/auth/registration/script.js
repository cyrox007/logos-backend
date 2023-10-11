logos.registration = {
    data: {
        form: document.getElementById('registration-form'),
        errorData: {},
        fields: document.querySelectorAll('.registration__form_input'),
        moncCheckbox: document.querySelector("input[name='is-monc']"),
        holyOrderCheckbox: document.querySelector("input[name='holy-orders']"),
        holyOrderList: {
            initial: {
                psalmreader: 'чтец',
                subdeacon: "иподьякон"
            },
            white: {
                deacon: 'дьякон',
                protodeacon: "протодьякон",
                priest: 'иерей',
                archpriest: 'протоиерей',
            },
            black: {
                deacon: 'иеродьякон',
                protodeacon: "архидьякон",
                priest: 'иеромонах',
                archpriest: 'игумен',
                archimandrite: 'архимандрит',
                bishop: 'епископ',
                archbishop: 'архиепископ',
                metropolitan: 'митрополит',
            }
        }
    },
    handrels: {
        checkField: (field) => {
            if (field.value === '') {
                return {
                    typeErr: `${field.getAttribute('name')}`,
                    msg: `Поле ${field.getAttribute('name')} пустое`
                };
            }
            
            if (field.value.trim().length <= 0) {
                return {
                    typeErr: `${field.getAttribute('name')}`,
                    msg: `Поле ${field.getAttribute('name')} не может состоять только из пробелов`
                };
            }

            if (field.value.length < 2) {
                return {
                    typeErr: `${field.getAttribute('name')}`,
                    msg: `Значение поля ${field.getAttribute('name')} слишком короткое`
                };
            }

            const mailRegex = /^([a-zA-Z0-9_+-]+)(@)[a-zA-Z0-9_-]+([.][a-zA-Z0-9_-]+)+$/;
            if (field.getAttribute('type') === 'email' && !mailRegex.test(field.value)) {
                return {
                    typeErr: `${field.getAttribute('name')}`,
                    msg: `Поле Email введено не корректно`
                };
            }

            const cyrillicRegex =  /^[а-яА-ЯёЁ]+$/;
            if (field.getAttribute('name') === 'password') {
                if (cyrillicRegex.test(field.value)) {
                    return {
                        typeErr: `${field.getAttribute('name')}`,
                        msg: `Поле пароля может содержать только английские буквы и символы`
                    };
                } 
                if (field.value.length < 6) {
                    return {
                        typeErr: `${field.getAttribute('name')}`,
                        msg: `Поле пароля должно быть быть больше 6 символов`
                    };
                }
            }
            if (field.getAttribute('name') === 'r_password') {
                if (cyrillicRegex.test(field.value)) {
                    return {
                        typeErr: `${field.getAttribute('name')}`,
                        msg: `Поле пароля может содержать только английские буквы и символы`
                    };
                } 
                if (field.value.length < 6) {
                    return {
                        typeErr: `${field.getAttribute('name')}`,
                        msg: `Поле пароля должно быть быть больше 6 символов`
                    };
                }
                if (field.value !== document.querySelector('input[name="password"]').value) {
                    return {
                        typeErr: `${field.getAttribute('name')}`,
                        msg: `Поля не совпадают`
                    };
                }
            }

            const phoneRegex = /^(\s*)?(\+)?([- _():=+]?\d[- _():=+]?){10,14}(\s*)?$/;
            if (field.getAttribute('name') === 'phone') {
                if (!phoneRegex.test(field.value)) {
                    return {
                        typeErr: `${field.getAttribute('name')}`,
                        msg: `Номер телефона указан некорректно`
                    };
                }
            }

            return null;
        },
        updateHolyOrdersList: () => {
            if (logos.registration.data.moncCheckbox.checked) {
                return { ...logos.registration.data.holyOrderList.initial, ...logos.registration.data.holyOrderList.black }
            } else {
                return { ...logos.registration.data.holyOrderList.initial, ...logos.registration.data.holyOrderList.white }
            }
        },
    },
    methods: {
        setFieldStatus: (el) => {
            if (el.classList.contains("error")) {
                el.classList.remove('error');
                const objKey = el.getAttribute("name");
                
                delete logos.registration.data.errorData[objKey];
                
            } else if (el.classList.contains('currect')) {
                el.classList.remove("currect");
            }
            
            let error = logos.registration.handrels.checkField(el);
    
            if (error != null) {
                el.classList.add('error');
                logos.registration.data.errorData[el.getAttribute("name")] = error;
            } else {
                el.classList.add('currect');
            }
        },
        showMoncField: () => {
            if (logos.registration.data.moncCheckbox.checked) {
                document.getElementById("monc-name-field").style.display = 'block';
            } else {
                document.getElementById("monc-name-field").style.display = 'none';
            }
        },
        
        showHolyOrdersField: () => {
            let selectList = document.getElementById("holy-orders-list");
            if (logos.registration.data.holyOrderCheckbox.checked) {
                document.getElementById("holy-orders-field").style.display = 'block';
                const list = logos.registration.handrels.updateHolyOrdersList();
                selectList.innerHTML = '';
                for (const key in list) {
                    
                    const option = document.createElement('option');
                    option.setAttribute('value', key);
                    option.textContent = list[key];
                    selectList.appendChild(option);
                }
            } else {
                document.getElementById("holy-orders-field").style.display = 'none';
                selectList.innerHTML = '';
            }
        },
        sendFormData: async () => {
            let data = {
                ip_hash: document.getElementById("iphash").value,
                requestToken: document.getElementById('request-tokent').value,
                sig: document.getElementById('sig').value,

                first_name: document.getElementById('first-name').value,
                last_name: document.getElementById('last-name').value,
                patronymic: document.getElementById('patronymic').value,
                email: document.getElementById('email').value,
                phone: document.getElementById('phone').value,
                password: document.getElementById('password').value,
                
                is_monc: document.getElementById('is-monc').checked,
                monc_name: document.getElementById('is-monc').checked ? document.getElementById('monc-name').value : null,
                holy_orders: document.getElementById('holy-orders').checked,
                holy_orders_list: document.getElementById('holy-orders').checked ? document.getElementById('holy-orders-list').options[document.getElementById('holy-orders-list').selectedIndex].text : null,
                country: document.getElementById('country').value,
                city: document.getElementById('city').value
            }
            
            let response = await fetch('/registration', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json;charset=utf-8'
                },
                body: JSON.stringify(data)
            });
            let result = await response.json();

            console.log(result);
        }
    }
};
(function () {
    logos.registration.methods.showMoncField();
    logos.registration.methods.showHolyOrdersField();
    
    logos.registration.data.moncCheckbox.addEventListener('change', () => {
        logos.registration.methods.showMoncField();
        logos.registration.methods.showHolyOrdersField();
    });

    logos.registration.data.holyOrderCheckbox.addEventListener('change', () => {
        logos.registration.methods.showHolyOrdersField();
    });

    logos.registration.data.fields.forEach(el=>el.addEventListener('change', () => {
        logos.registration.methods.setFieldStatus(el);
        if (Object.keys(logos.registration.data.errorData).length > 0) {
            document.getElementById('btn-submit').disabled = true;
            document.querySelector('.registration__form_errors').querySelector('ul').innerHTML = '';
            document.querySelector('.registration__form_errors').classList.add('visible');
            for (const key in logos.registration.data.errorData) {
                let list = document.querySelector('.registration__form_errors').querySelector('ul');
                let node = document.createElement('li');
                node.textContent = `${key}: ${logos.registration.data.errorData[key].msg}`;
                list.appendChild(node);
            }
        } else {
            document.getElementById('btn-submit').disabled = false;
            document.querySelector('.registration__form_errors').classList.remove('visible');
            document.querySelector('.registration__form_errors').querySelector('ul').innerHTML = '';
        }
        
    }));

    logos.registration.data.form.addEventListener('submit', (event)=>{
        event.preventDefault();
        logos.registration.methods.sendFormData();
    });
})();