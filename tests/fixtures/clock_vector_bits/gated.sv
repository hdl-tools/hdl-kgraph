// #661: a gated clock per bit. All bits of `gck` are gated from one clock, so no
// crossing between them; but where the clock is a vector, too, they are not one.
module icg(input logic i, e, output logic o);
  logic l;
  always_latch if (!i) l <= e;
  assign o = i & l;
endmodule

module gated_bits(input logic clk, d, input logic [1:0] ei, output logic b);
  logic [1:0] gck, en;
  logic a;
  always_ff @(posedge clk) en <= ei;
  for (genvar i = 0; i < 2; i++) assign gck[i] = clk & en[i];
  always_ff @(posedge gck[0]) a <= d;
  always_ff @(posedge gck[1]) b <= a;
endmodule

module gated_by_input(input logic clk, d, input logic [1:0] en, output logic b);
  logic [1:0] gck;
  logic a, z;
  always_ff @(posedge clk) z <= d;
  assign gck[0] = clk & en[0];
  assign gck[1] = clk & en[1];
  always_ff @(posedge gck[0]) a <= z;
  always_ff @(posedge gck[1]) b <= a;
endmodule

module gated_cells(input logic clk, d, input logic [1:0] en, output logic b);
  logic [1:0] gck;
  logic a;
  icg u_icg [1:0] (.i(clk), .e(en), .o(gck));
  always_ff @(posedge gck[0]) a <= d;
  always_ff @(posedge gck[1]) b <= a;
endmodule

module gated_vector(input logic [1:0] ck, input logic d, ei, output logic b);
  logic [1:0] gck, en;
  logic a;
  always_ff @(posedge ck[0]) en[0] <= ei;
  always_ff @(posedge ck[1]) en[1] <= ei;
  for (genvar i = 0; i < 2; i++) assign gck[i] = ck[i] & en[i];
  always_ff @(posedge gck[0]) a <= d;
  always_ff @(posedge gck[1]) b <= a;
endmodule
