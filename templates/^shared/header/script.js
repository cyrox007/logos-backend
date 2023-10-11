logos.navigate = {
    data: {
        mobileBtn: document.getElementById('mobile-btn'),
        mobileMenu: document.getElementById('mobile-nav')
    },
    handler: {
        checkActiveMenu: () => {

        }
    },
    methods: {
        showMenu: () => {
            logos.navigate.data.mobileMenu.classList.toggle('active');
        }
    }
};
(function(){
    logos.navigate.data.mobileBtn.addEventListener('click', logos.navigate.methods.showMenu);
}());