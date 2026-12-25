// #587: one bit of a register, selected by a constant that the module does not declare.
localparam int U = 6;

module cell2 (input logic clk, input logic d, output logic q);
  logic meta;
  always_ff @(posedge clk) begin meta <= d; q <= meta; end
endmodule

module by_import (input logic ca, cb, input logic [7:0] d, output logic r);
  import pk::*;
  logic [7:0] q;
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) begin s <= q[K - 1]; r <= s; end
endmodule

module by_scope (input logic ca, cb, input logic [7:0] d, output logic r);
  logic [7:0] q;
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) begin s <= q[pk::C]; r <= s; end
endmodule

module by_unit (input logic ca, cb, input logic [7:0] d, output logic r);
  logic [7:0] q;
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) begin s <= q[U]; r <= s; end
endmodule

module by_export (input logic ca, cb, input logic [7:0] d, output logic r);
  import again::*;
  logic [7:0] q;
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) begin s <= q[K]; r <= s; end
endmodule

// Two places, one bit: ZERO is 0.
module two_places (input logic ca, cb, input logic [7:0] d, output logic r, t);
  import pk::ZERO;
  logic [7:0] q;
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) begin s <= q[0]; r <= s; end
  cell2 u (.clk(cb), .d(q[ZERO]), .q(t));
endmodule

// `K` is a net, whatever a package has under the name.
module by_net (input logic ca, cb, input logic [7:0] d, input logic [2:0] K, output logic r);
  import pk::*;
  logic [7:0] q;
  logic s;
  always_ff @(posedge ca) q <= d;
  always_ff @(posedge cb) begin s <= q[K]; r <= s; end
endmodule
