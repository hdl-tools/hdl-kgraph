// #483: as tested.sv, with a macro the file expands: `SRC is d or a_q.
module expanded(input logic clk_a, input logic clk_b, input logic d, output logic q, output logic r);
  logic a_q, s1, s2;
  always_ff @(posedge clk_a) a_q <= d;
  always_ff @(posedge clk_b) begin
    sync_pkg::sync2(a_q, s1, s2);
    q <= s2;
  end
  always_ff @(posedge clk_b) r <= `SRC;
endmodule
