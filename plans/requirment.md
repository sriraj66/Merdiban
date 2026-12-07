I want to Create an Billing + Accounts software know as Merdiban.

Purpose: My client is having an Oil retail and production Shop he need an Invetroy , billing, convertion, accounts softwate.

Overview:
My client has an 4 companites, eg one is for production which produce ginglerly oil gorundnet oil and some more. whre it seel to his own company. 

take an eg
Company A -> Produce M,N
Company B -> Produce O,P
Company C -> Sell N things
Company D -> Sell N things 
(own products and traded products)


I want to Mange N company Accoiunts witin the single software.


Now Ill explain some in detail

Day Book:

Day Book is the purpose of maintaing the Cash balance (inhand).

it holds date, Ref.No, Name -> description , debit, credit, sno.

it will maintain per day cash flow.

To Add the record in Day book via Day Entry:
Day Entry:
Day entry where the input filed it contins
Name, Address,City,GSTIN,CODE [CJO,CASH]
CJO -> Journal Record whare it the cash is recived via NEFT, UPI
CASH -> Is recived in hand

Enty Column:
s/no,CODE,DES,NARRATION,AMOUTN,D/C,QTY
 

Account Statement

DATA, NARATION, QTY DEBT CREDIT BAL

Keep in mind NARATION = DESCRIPTION

While Billing

the stock balanace need to be shown if the enter the stock code.

s/no,code,item name, gst % qty rate amount.


When User loged in they need to selecte which company they need to enter. also the need to have an option to swith company in between.

Company name, city,, address, from date , to datae, code (company code)


Conversion:
In production company the wher producing some products. also they will buy some other product from out side.

eg A company bus 5 TIN's of oil and converting that into 1L package, 5Liter Package . liket that.

Conversin (Pre entered.) Type CO.

s/no code itenamName gst rate rate1 -> rate1 measn without tax, final amount (qty * rate)

above this rable also ther is one mode inclide tax or not. if include tax is check in, need to amount aty * rate
if it is not chekedi in rate1 * qty


Then stotck report.

Item Code, Item name , closing (current stock Number)

Tax invoice two types:
credit & cash
creadit beas upi,neft
cash meash -> inhand

S/No , Code, Item Name, gst%,  qty, rate, rate1, amt


Before bililling Need to selec the customer -> billing items and purchae done.


Purchae add flow:
Date , bill no , invoice number, invoice date.
S/No , Code, Item Name, gst%,  qty, rate, rate1, amt

Customer legger
NAME, ADDress 1, address 2 city, mobile, gstin type, opening, default narattion, stock code, group, class (assets,bank,customers,expensi,income,other,purchase,sales,suppilers),code,A.code,pincode

Date narration qty deb credit balance

new customer added to the legger.

Two Tpyes of customers
one is Trade debitors -> selling product to us
Trade creditors -> getting product from us.

Invetroy
for edit, code itemn name, tamil name , thanglsh, parTno,counter,UMS,Forumla rate,decimal,brand,class,gst % ope.stk opeRate cost Rate.

Name, Code, parNo -> type 01 in code means auto fill the details, GRR Name, Formula, rate, costrate,UMS (NOS,BOX,KGS),GST,HSN

eg Name-> OIL 5KG 10 
GRR Name -> OIL 5KG
Formula -> 10

Here Take an eg [Entried Made by us]
Name : Gingerly OIL 15KG Tin 
Gr Name Meas: Gingerly Oil Tin 
Formula -> need to put the unit in liters. 1 Tin or 15Kg continas 16.5 lites

2: Gingerly oil 500ML (20PKT) was the name GR name will be Gingerly oil 500ML formula will be (500*20qty)/1000 -> 10.


For Talling with the invetory
Item Code, Item Name, Bill QTY, ACTUAL QTY AMT, BILL AMT, ACTUAL AMT



Here for Customs we have some good quality customers for them we can give some product at discount rate -> while billing it must be fetched from the customer status.`