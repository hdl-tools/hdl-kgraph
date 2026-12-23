// An SV top instancing a VHDL leaf (vleaf.vhd) twice: u_x and u_w.
module stop (input logic ca, cb, d0, d1, output logic q0, q1);
  vleaf u_x (.ca(ca), .cb(cb), .d(d0), .q(q0));
  vleaf u_w (.ca(ca), .cb(cb), .d(d1), .q(q1));
endmodule
