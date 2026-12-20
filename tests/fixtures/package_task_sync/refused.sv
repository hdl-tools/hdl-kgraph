// #284: package task calls that keep the conservative facts.
module pt_logic(input logic clk_a, input logic clk_b, input logic d, input logic en,
                output logic q);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync_pkg::sync2_logic(a_q, en, s1, s2);
    q <= s2;
  end
endmodule

module pt_wait(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync_pkg::sync2_wait(a_q, s1, s2);
    q <= s2;
  end
endmodule

// Both wildcard packages declare sync2: the name is ambiguous.
module pt_ambiguous(input logic clk_a, input logic clk_b, input logic d, output logic q);
  import sync_pkg::*;
  import other_pkg::*;
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync2(a_q, s1, s2);
    q <= s2;
  end
endmodule

// A select argument is not a bare net.
module pt_select(input logic clk_a, input logic clk_b, input logic d, output logic q);
  logic a_q;
  logic [1:0] s;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync_pkg::sync2(a_q, s[0], s[1]);
    q <= s[1];
  end
endmodule
