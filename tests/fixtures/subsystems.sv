// #171 fixture: a SoC top with five child subsystems.
//   u_cpu <-> u_dma : connected through the shared data net `irq` (named, 1.0)
//   u_mon           : reads `irq` through an implicit `.*` binding (0.8)
//   u_cpu, u_dma, u_mem : share the top-level clock `clk` and reset `rst_n`
//   u_dma, u_mem    : both speak valid/ready on their stream ports (0.6)
//   u_dbg           : isolated (own clock, no shared nets, no protocol)
module alu_core (
    input  logic       clk,
    input  logic       rst_n,
    input  logic [7:0] a,
    output logic [7:0] y
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) y <= '0;
    else y <= a + 8'd1;
endmodule

module cpu_sub (
    input  logic clk,
    input  logic rst_n,
    input  logic irq_i,
    output logic [7:0] y_o
);
  logic [7:0] acc;
  alu_core u_alu0 (.clk(clk), .rst_n(rst_n), .a(acc), .y(y_o));
  alu_core u_alu1 (.clk(clk), .rst_n(rst_n), .a(y_o), .y(acc));
endmodule

module dma_engine (
    input  logic       clk,
    input  logic       rst_n,
    output logic       irq_o,
    output logic       m_valid,
    input  logic       m_ready,
    output logic [7:0] m_data
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) irq_o <= 1'b0;
    else irq_o <= m_ready;
  assign m_valid = 1'b1;
  assign m_data  = 8'h00;
endmodule

module mem_ctrl (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       s_valid,
    output logic       s_ready,
    input  logic [7:0] s_data
);
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) s_ready <= 1'b0;
    else s_ready <= s_valid;
endmodule

module debug_unit (
    input  logic dbg_clk,
    output logic dbg_o
);
  always_ff @(posedge dbg_clk) dbg_o <= ~dbg_o;
endmodule

module irq_mon (
    input  logic irq,
    output logic seen
);
  assign seen = irq;
endmodule

module soc_top (
    input  logic       clk,
    input  logic       rst_n,
    input  logic       dbg_clk,
    output logic [7:0] y,
    output logic       dbg
);
  logic irq;
  logic m_valid, m_ready;
  logic [7:0] m_data;
  logic s_ready_unused;
  logic seen;

  cpu_sub u_cpu (.clk(clk), .rst_n(rst_n), .irq_i(irq), .y_o(y));
  dma_engine u_dma (
      .clk(clk), .rst_n(rst_n), .irq_o(irq),
      .m_valid(m_valid), .m_ready(m_ready), .m_data(m_data)
  );
  mem_ctrl u_mem (
      .clk(clk), .rst_n(rst_n),
      .s_valid(1'b0), .s_ready(s_ready_unused), .s_data(8'h00)
  );
  irq_mon u_mon (.*);
  debug_unit u_dbg (.dbg_clk(dbg_clk), .dbg_o(dbg));
endmodule
