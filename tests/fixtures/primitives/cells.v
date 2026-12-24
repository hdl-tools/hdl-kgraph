// #629: a cell library as vendors write it: a truth table per user-defined
// primitive, and a `celldefine module around it.
`celldefine

primitive udp_dff (out, in, clk, clr_, set_, NOTIFIER);
  output out;
  input in, clk, clr_, set_, NOTIFIER;
  reg out;
  table
  // in clk clr_ set_ NOT : Qt : Qt+1
     0   r   ?    1    ?  : ?  :  0 ; // clock in 0
     1   r   1    ?    ?  : ?  :  1 ; // clock in 1
     1   *   1    ?    ?  : 1  :  1 ; // reduce pessimism
     0   *   ?    1    ?  : 0  :  0 ;
     ?   f   ?    ?    ?  : ?  :  - ; /* no change on the falling edge */
     *   b   ?    ?    ?  : ?  :  - ;
     ?   ?   ?    0    ?  : ?  :  1 ; // set, before clear
     ?   b   1    *    ?  : 1  :  1 ;
     1   x   1    *    ?  : 1  :  1 ;
     ?   ?   0    1    ?  : ?  :  0 ;
     ?   b   *    1    ?  : 0  :  0 ;
     0   x   *    1    ?  : 0  :  0 ;
     ?   ?   ?    ?    *  : ?  :  x ; // a timing check failed
  endtable
endprimitive

primitive udp_mux2 (out, in0, in1, sel);
  output out;
  input in0, in1, sel;
  table
    1  ?  0 : 1 ;
    0  ?  0 : 0 ;
    ?  1  1 : 1 ;
    ?  0  1 : 0 ;
    0  0  x : 0 ;
    1  1  x : 1 ;
  endtable
endprimitive

primitive udp_latch (output reg q, input d, input g);
  table 0 1 : ? : 0; 1 1 : ? : 1; ? 0 : ? : -; endtable
endprimitive

primitive udp_buf (output o, input i);
  table 0 : 0; 1 : 1; endtable
endprimitive

primitive udp_inv (output o, input i);
  table 0 : 1; 1 : 0; endtable
endprimitive

primitive udp_unused (output o, input i);
  table 0 : 0; 1 : 1; endtable
endprimitive

module DFFRS (output Q, input D, CK, RN, SN);
  reg NOTIFIER;
  udp_dff (Q, D, CK, RN, SN, NOTIFIER);
  specify
    (posedge CK => (Q +: D)) = (0.1, 0.1);
    $setuphold(posedge CK, D, 0.1, 0.1, NOTIFIER);
  endspecify
endmodule

module MX2 (output Y, input A, B, S0);
  udp_mux2 #0.01 u0 (Y, A, B, S0);
endmodule

`endcelldefine
