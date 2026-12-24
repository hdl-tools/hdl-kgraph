// Registers that synthesis splits into bits or elements (#589): the netlist
// calls them `a_q_reg_3_` and their nets `a_q_3_`.
package bits_pkg;
  typedef logic [3:0] word_t;
endpackage
module bleaf(input logic ca, cb, input logic d, output logic [5:0] z);
  typedef logic [3:0] nib_t;
  logic [3:0] packed_q;
  logic array_q [4];
  logic [3:0] mem_q [2];
  nib_t type_q;
  bits_pkg::word_t pkg_q;
  logic one_q;
  always_ff @(posedge ca) begin
    packed_q[3] <= d;
    array_q[3] <= d;
    mem_q[1] <= {4{d}};
    type_q[3] <= d;
    pkg_q[3] <= d;
    one_q <= d;
  end
  always_ff @(posedge cb) z <= {packed_q[3], array_q[3], mem_q[1][2], type_q[3], pkg_q[3], one_q};
  if (1) begin : gg
    logic gen_q [4];
    logic y;
    always_ff @(posedge ca) gen_q[3] <= d;
    always_ff @(posedge cb) y <= gen_q[3];
  end
endmodule
// The net that a name spells out is that net, not a bit.
module blit(input logic ca, cb, input logic d, output logic y);
  logic array_q [4];
  logic array_q_3_;
  assign array_q_3_ = d;
  always_ff @(posedge ca) array_q[3] <= array_q_3_;
  always_ff @(posedge cb) y <= array_q[3];
endmodule
module btop(input logic ca, cb, d, output logic [5:0] z0, z1, output logic y);
  bleaf u0 (.ca, .cb, .d, .z(z0));
  bleaf u1 (.ca, .cb, .d, .z(z1));
  blit ul (.ca, .cb, .d, .y);
endmodule
