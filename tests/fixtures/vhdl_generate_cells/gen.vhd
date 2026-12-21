library ieee; use ieee.std_logic_1164.all;
entity sync_f is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of sync_f is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_i is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of sync_i is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_c is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of sync_c is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_n is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of sync_n is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity sync_b is port (clk, d : in std_logic; q : out std_logic); end entity;
architecture rtl of sync_b is begin
  process (clk) begin if rising_edge(clk) then q <= d; end if; end process;
end architecture;

-- #352: the instances inside VHDL generate statements and a block.
library ieee; use ieee.std_logic_1164.all;
entity mid is port (clk_b, d : in std_logic; q : out std_logic_vector(1 downto 0)); end entity;
architecture rtl of mid is begin
  GEN_BLK : for i in 0 to 1 generate
    u_sync : entity work.sync_f port map (clk => clk_b, d => d, q => q(i));
  end generate;
end architecture;

library ieee; use ieee.std_logic_1164.all;
entity top is
  port (clk_a, clk_b, d : in std_logic; q : out std_logic_vector(6 downto 0));
end entity;
architecture rtl of top is
  signal a_q : std_logic;
begin
  process (clk_a) begin if rising_edge(clk_a) then a_q <= d; end if; end process;
  u_mid : entity work.mid port map (clk_b => clk_b, d => a_q, q => q(1 downto 0));
  g_if : if true generate
    u_si : entity work.sync_i port map (clk => clk_b, d => a_q, q => q(2));
  end generate;
  g_case : case 1 generate
    when alt : 1 => u_sc : entity work.sync_c port map (clk => clk_b, d => a_q, q => q(3));
  end generate;
  outer : for j in 0 to 1 generate
    inner : if j = 0 generate
      u_sn : entity work.sync_n port map (clk => clk_b, d => a_q, q => q(4 + j));
    end generate;
  end generate;
  blk : block begin
    u_sb : entity work.sync_b port map (clk => clk_b, d => a_q, q => q(6));
  end block;
end architecture;
